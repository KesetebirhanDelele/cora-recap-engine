"""
Alert when a Cora call breaks the calling window or the holiday pause (spec/56).

ONE alert and ONE email per problem, however many calls are involved. Two problems are tracked separately:
`calling_window_violation` and `holiday_call_violation`. While an alert is open (active OR acknowledged) further bad
calls only raise its count. After a person RESOLVES it, only calls made after that moment can open a new one. It never
resolves itself, so a nightly repeat does not email every night.

Looks at what actually happened, not at what the dialer intended: call records (Synthflow start time, so a call the
provider placed late is caught) plus completed dialer launches (so a missing call record does not hide a call). A call is
judged in the same timezone the dialer uses, which is normally Central; this cannot see where a person really is.
Reads only, apart from the alert row and one app_config marker.
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.app_config import get_bool, get_str, set_config_value
from app.core.campaign_schedule import (
    ADDED_DATE_KEYS,
    _get_window,
    call_closed_checker,
    canonical_timezone,
)
from app.models.call_event import CallEvent
from app.models.scheduled_job import ScheduledJob

logger = logging.getLogger(__name__)

WINDOW_ALERT = "calling_window_violation"
HOLIDAY_ALERT = "holiday_call_violation"
_LABEL = {WINDOW_ALERT: "outside the allowed calling hours", HOLIDAY_ALERT: "on a holiday or other no-call date"}
RULES_STATE_KEY = "calling_violation_rules_state"

# Never allowed whatever the settings say (Ali, 2026-11-28), so widening the window by mistake is still caught.
FLOOR_START_HOUR, FLOOR_END_HOUR = 8, 21
# A call launched just before closing can start ringing a little after it.
CLOSE_GRACE_MINUTES = 5
_SAME_CALL = timedelta(minutes=30)  # a dialer launch and its call record closer than this are one call
_LOOKBACK = timedelta(hours=48)     # how far back a NEW alert looks
_MAX_COUNT_SPAN = timedelta(days=30)
_CAMPAIGNS = ("new lead", "cold lead")
_MAX_LINES = 5


@dataclass(frozen=True)
class Call:
    at: datetime       # aware UTC
    phone: str         # digits only; may be empty
    campaign: str      # "new lead" | "cold lead"
    tz_name: str


def judge(
    local: datetime, active_days: set[int], start_hour: int, end_hour: int, closed: Callable[[date], bool] | None,
) -> str | None:
    """Which rule a call at this local time broke, or None."""
    if closed and closed(local.date()):
        return HOLIDAY_ALERT
    minute = local.hour * 60 + local.minute
    opens = max(start_hour, FLOOR_START_HOUR) * 60
    closes = min(end_hour, FLOOR_END_HOUR) * 60 + CLOSE_GRACE_MINUTES
    if local.weekday() not in active_days or not opens <= minute < closes:
        return WINDOW_ALERT
    return None


def _aware(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))[-10:]


def _campaign(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", " ")


def _tz(value: Any, default: str) -> str:
    if isinstance(value, str) and value.strip():
        name = canonical_timezone(value)
        try:
            ZoneInfo(name)
            return name
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return default


def load_calls(session: Session, settings: Any, since: datetime, include_launches: bool = True) -> list[Call]:
    """Cora campaign calls that started at or after `since`, one entry per real call."""
    default_tz = settings.default_timezone
    started = func.coalesce(CallEvent.call_started_at, CallEvent.start_time_utc)
    records = session.execute(
        select(
            CallEvent.call_started_at, CallEvent.start_time_utc, CallEvent.campaign_name,
            CallEvent.raw_payload_json["phone_number_to"].as_string(),
            CallEvent.raw_payload_json["timezone"].as_string(), CallEvent.direction, CallEvent.report_excluded,
        ).where(started >= since)
    ).all()
    calls = [
        Call(_aware(first or second), _digits(phone), _campaign(campaign), _tz(tz_name, default_tz))
        for first, second, campaign, phone, tz_name, direction, excluded in records
        if _campaign(campaign) in _CAMPAIGNS and (direction or "").lower() != "inbound" and not excluded
    ]
    if include_launches:
        launches = session.execute(
            select(ScheduledJob.updated_at, ScheduledJob.payload_json).where(
                ScheduledJob.job_type == "launch_outbound_call", ScheduledJob.status == "completed",
                ScheduledJob.updated_at >= since,
            )
        ).all()
        for finished, payload in launches:
            payload = payload or {}
            launch = Call(_aware(finished), _digits(payload.get("phone_number")), _campaign(payload.get("campaign_name")),
                          default_tz)
            if launch.campaign in _CAMPAIGNS and not any(
                launch.phone and c.phone == launch.phone and abs(c.at - launch.at) <= _SAME_CALL for c in calls
            ):
                calls.append(launch)
    return sorted(calls, key=lambda c: c.at)


def _rules_since(session: Session, settings: Any, now: datetime) -> datetime:
    """When the current rules were first seen. Calls before that were made under other rules and are not judged, so
    narrowing the window or adding a date never raises an alert about the past. First run: starts now."""
    parts = [str(_get_window(c, settings, session)) for c in _CAMPAIGNS]
    parts.append(str(get_bool("holiday_call_pause_enabled", session, settings, True)))
    parts += [get_str(key, session, settings, "") for key in ADDED_DATE_KEYS]
    fingerprint = hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]
    stored_since, _, stored_print = get_str(RULES_STATE_KEY, session, settings, "").partition("|")
    if stored_print == fingerprint:
        try:
            return _aware(stored_since)
        except ValueError:
            pass
    set_config_value(session, RULES_STATE_KEY, f"{now.isoformat()}|{fingerprint}", updated_by="auto: calling-rules alert")
    return now


def _rows(session: Session, alert_type: str) -> tuple[Any, datetime | None]:
    """(the open alert row or None, when this problem was last resolved or None)."""
    open_row = session.execute(text(
        "SELECT id, created_at, current_value FROM alert_events "
        "WHERE alert_type = :t AND status IN ('active', 'acknowledged') ORDER BY created_at DESC LIMIT 1"
    ), {"t": alert_type}).fetchone()
    resolved = session.execute(text(
        "SELECT max(resolved_at) FROM alert_events WHERE alert_type = :t AND status = 'resolved'"
    ), {"t": alert_type}).scalar()
    return open_row, _aware(resolved) if resolved else None


def _message(alert_type: str, calls: list[Call], count: int) -> str:
    lines = [
        f"- {c.at.astimezone(ZoneInfo(c.tz_name)):%a %b %d %I:%M %p} {c.tz_name}: {c.campaign.title()}, "
        f"number ending {c.phone[-4:] or 'unknown'}"
        for c in calls[-_MAX_LINES:]
    ]
    return (
        f"Cora called {_LABEL[alert_type]}: {count} call(s) so far. This is the only email for this problem; the count "
        "updates on the dashboard. Fix the cause, then press Resolve (a new alert can only come from later calls). "
        "To stop calling now, pause outbound campaigns.\nMost recent:\n" + "\n".join(lines)
    )


def run_calling_violation_check(session: Session, settings: Any, now: datetime | None = None) -> dict[str, int]:
    """Open or update at most one alert per problem. Returns {alert_type: calls counted this pass}. Caller commits."""
    from app.core.mode_flags import get_mode_flags
    from app.models.alert_event import AlertEvent
    from app.services.alerting import _send_alert_email

    if not get_bool("calling_violation_alert_enabled", session, settings, True):
        return {}
    now = now or datetime.now(tz=timezone.utc)
    rules_since = _rules_since(session, settings, now)
    state = {kind: _rows(session, kind) for kind in (WINDOW_ALERT, HOLIDAY_ALERT)}

    floors: dict[str, datetime] = {}
    for kind, (open_row, resolved_at) in state.items():
        # An open alert counts from its own start; a new one looks back 48 hours.
        start = _aware(open_row[1]) - _LOOKBACK if open_row else now - _LOOKBACK
        floor = max(start, rules_since, now - _MAX_COUNT_SPAN)
        floors[kind] = max(floor, resolved_at) if resolved_at else floor

    # Shadow mode completes launch jobs without calling anyone.
    shadow = get_mode_flags(session, settings).shadow_mode_enabled
    calls = load_calls(session, settings, min(floors.values()), include_launches=not shadow)
    closed = call_closed_checker(settings, session)
    windows = {c: _get_window(c, settings, session) for c in _CAMPAIGNS}

    found: dict[str, list[Call]] = {WINDOW_ALERT: [], HOLIDAY_ALERT: []}
    for call in calls:
        kind = judge(call.at.astimezone(ZoneInfo(call.tz_name)), *windows[call.campaign], closed)
        if kind and call.at >= floors[kind]:
            found[kind].append(call)

    counts: dict[str, int] = {}
    for kind, bad in found.items():
        if not bad:
            continue
        counts[kind] = len(bad)
        open_row = state[kind][0]
        if open_row:
            total = max(len(bad), int(open_row[2] or 0))
            session.execute(text(
                "UPDATE alert_events SET current_value = :v, message = :m, last_seen_at = :n WHERE id = :i"
            ), {"v": float(total), "m": _message(kind, bad, total), "n": now, "i": open_row[0]})
            continue
        alert_id, message = str(uuid.uuid4()), _message(kind, bad, len(bad))
        session.add(AlertEvent(
            id=alert_id, alert_type=kind, severity="critical", status="active", current_value=float(len(bad)),
            threshold=1.0, message=message, email_sent_at=now, last_seen_at=now, created_at=now,
        ))
        session.flush()
        _send_alert_email(settings=settings, alert_id=alert_id, alert_type=kind, severity="critical",
                          message=message, now=now)
        logger.error("calling_violation_alert: opened %s with %d call(s)", kind, len(bad))
    return counts
