"""
When the GHL shared voice agent may be asked to call (spec/57, chunk C4). Pure functions.

Writing the four call fields IS the call, and GHL only dials inside its own window and only on the days the agent is
enabled; a request outside them is queued by GHL (unverified for how long) and its content may be stale when it dials.
So Cora sends a request only when GHL would dial it now, and otherwise holds the job until the window opens.

This is IN ADDITION to the contact-local calling window and the holiday pause that every Cora call already passes
(`app/core/campaign_schedule.py`); a held job re-runs all of them when it comes back.

Defaults are the GHL workflow `Shared_Voice_Agent` Settings as Kes showed them (screenshot 2026-12-02): time window
10:00 AM to 8:00 PM, all seven days; Kes states the voice agent itself runs 24/7, so the WORKFLOW window is the only GHL
limit. Central time is Kes's statement, not read from GHL. The dashboard Settings page holds the values
(`shared_agent_active_days`, `shared_agent_active_start_hour`, `shared_agent_active_end_hour`), so a change in GHL is a
setting change, not a code change. Days use ISO numbering (0 = Monday ... 6 = Sunday), as the other windows do.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# The GHL account / workflow timezone. UNVERIFIED beyond "Central" in Kes's report; fixed here on purpose.
WORKFLOW_TZ = "America/Chicago"

DEFAULT_DAYS = frozenset({0, 1, 2, 3, 4, 5, 6})
DEFAULT_START_HOUR = 10
DEFAULT_END_HOUR = 20

# GHL allows one call per contact per day across ALL agents; a second is held until the next day.
ONE_CALL_PER_CONTACT_HOURS = 24

_LOOKAHEAD_DAYS = 14


@dataclass(frozen=True)
class Schedule:
    days: frozenset[int] = DEFAULT_DAYS
    start_hour: int = DEFAULT_START_HOUR
    end_hour: int = DEFAULT_END_HOUR          # exclusive
    tz: str = WORKFLOW_TZ


def parse_schedule(days_raw: object, start_raw: object, end_raw: object) -> Schedule:
    """Settings text -> Schedule. Any unusable value falls back to the DEFAULT for that part (10 to 20 Central, every day),
    never to an hours-free window: the hours always bound it. Never raises."""
    days: set[int] = set()
    if isinstance(days_raw, str):
        for part in days_raw.split(","):
            p = part.strip()
            if p.isdigit() and 0 <= int(p) <= 6:
                days.add(int(p))
    start, end = _hour(start_raw), _hour(end_raw)
    if start is None or end is None or not (0 <= start < end <= 24):
        start, end = DEFAULT_START_HOUR, DEFAULT_END_HOUR
    return Schedule(frozenset(days) if days else DEFAULT_DAYS, start, end)


def _hour(raw: object) -> int | None:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def validate_settings(days_raw: str | None, start_raw: str | None, end_raw: str | None) -> str | None:
    """None when the three setting values are acceptable to store, else a plain reason (used by the dashboard)."""
    if days_raw is not None:
        parts = [p.strip() for p in days_raw.split(",") if p.strip()]
        if not parts or any(not (p.isdigit() and 0 <= int(p) <= 6) for p in parts):
            return "active days must be numbers 0 to 6 (0 = Monday), separated by commas, at least one"
    for name, raw in (("start hour", start_raw), ("end hour", end_raw)):
        if raw is not None and _hour(raw) is None:
            return f"{name} must be a whole number"
    if start_raw is not None and end_raw is not None:
        s, e = _hour(start_raw), _hour(end_raw)
        if s is not None and e is not None and not (0 <= s < e <= 24):
            return "start hour must be 0 to 23 and less than the end hour (1 to 24)"
    return None


def _local(now: datetime, sched: Schedule) -> datetime:
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo(sched.tz))


def is_open(sched: Schedule, now: datetime) -> bool:
    local = _local(now, sched)
    return local.weekday() in sched.days and sched.start_hour <= local.hour < sched.end_hour


def next_open(sched: Schedule, now: datetime) -> datetime | None:
    """None when the window is open now, else the next moment it opens (UTC). If no day within two weeks is enabled
    (cannot happen with parse_schedule) the answer is two weeks out, so a job is held rather than sent."""
    if is_open(sched, now):
        return None
    local = _local(now, sched)
    for offset in range(_LOOKAHEAD_DAYS + 1):
        day = (local + timedelta(days=offset)).date()
        if day.weekday() not in sched.days:
            continue
        opens = datetime(day.year, day.month, day.day, sched.start_hour, tzinfo=ZoneInfo(sched.tz))
        if opens > local:
            return opens.astimezone(timezone.utc)
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) + timedelta(days=_LOOKAHEAD_DAYS)


# GHL holds a call that would ring after 8 PM in the PERSON's time zone and rings it the next morning from 8 AM their
# time, on any day, weekends included (2026-12-03 to 12-05: every Eastern number handed over after 7 PM Central rang at
# 7:25-8:17 AM Central the next day). 8 PM Eastern is 7 PM Central, and GHL dials about 3 minutes after a handoff (8 at
# most), so Kes's rule (2026-12-05) is one cutoff for EVERY call: no handoff at or after 6:45 PM Central. A call that
# misses it goes to the next allowed window (Friday evening -> Monday 10 AM).
LAST_HANDOFF_HOUR, LAST_HANDOFF_MINUTE = 18, 45


def too_late_for_today(sched: Schedule, now: datetime) -> bool:
    """True at or after the last handoff time (6:45 PM in the workflow's time zone, Central)."""
    local = _local(now, sched)
    return (local.hour, local.minute) >= (LAST_HANDOFF_HOUR, LAST_HANDOFF_MINUTE)


def next_day_open(sched: Schedule, now: datetime) -> datetime:
    """The opening of the window on the next enabled day AFTER today (Central), in UTC."""
    local = _local(now, sched)
    for offset in range(1, _LOOKAHEAD_DAYS + 1):
        day = (local + timedelta(days=offset)).date()
        if day.weekday() in sched.days:
            return datetime(day.year, day.month, day.day, sched.start_hour, tzinfo=ZoneInfo(sched.tz)).astimezone(timezone.utc)
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) + timedelta(days=_LOOKAHEAD_DAYS)


def blocked_until_from_logs(logs: list[dict], now: datetime, hours: int = ONE_CALL_PER_CONTACT_HOURS) -> datetime | None:
    """The moment GHL would let this contact be called again, from the contact's Voice AI call logs (any agent): the newest
    call inside the last `hours`, plus `hours`. None when there is no such call."""
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    newest: datetime | None = None
    for log in logs:
        try:
            created = datetime.fromisoformat(str(log.get("createdAt") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if aware - created < timedelta(hours=hours) and (newest is None or created > newest):
            newest = created
    return newest + timedelta(hours=hours) if newest else None
