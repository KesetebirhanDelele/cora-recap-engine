"""
Daily read of the official federal holiday calendar (OPM holidays.ics) for the holiday call pause (spec/56).

Saves this year's and later dates to app_config `holiday_call_pause_synced_dates`. The dialer reads that saved value and
never goes to the network. The saved dates can only ADD closed days to the built-in rules, so a missing, stale or
removed entry can never reopen calling on a rule holiday. A download that looks wrong is rejected and the last good
value stays. One-off closures by executive order are NOT in this calendar: use `holiday_call_pause_extra_dates`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.app_config import get_bool, get_str, set_config_value
from app.core.holidays import (
    federal_calendar_problem,
    holidays_for_year,
    parse_date_list,
    parse_federal_calendar,
)

logger = logging.getLogger(__name__)

SYNCED_KEY = "holiday_call_pause_synced_dates"
EXTRA_KEY = "holiday_call_pause_extra_dates"
LAST_OK_KEY = "holiday_calendar_last_success_at"
STALE_AFTER = timedelta(days=7)
_UPDATED_BY = "auto: federal holiday calendar"


@dataclass
class SyncResult:
    status: str                                   # "ok" | "disabled" | "fetch_failed" | "rejected"
    reason: str = ""
    alert: bool = False                           # a person should look
    new_dates: dict[str, str] = field(default_factory=dict)  # added by the calendar, unknown to the built-in rules


def fetch_calendar(url: str) -> str:
    response = httpx.get(url, timeout=30, follow_redirects=True, headers={"User-Agent": "cora-holiday-sync/1.0"})
    response.raise_for_status()
    return response.text


def _is_stale(last_ok: str, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(last_ok) > STALE_AFTER
    except (TypeError, ValueError):
        return True  # never succeeded


def sync_federal_calendar(
    session: Session, settings: Any, now: datetime, fetch: Callable[[str], str] = fetch_calendar,
) -> SyncResult:
    """Download, check, save. Caller commits. Safe to rerun."""
    if not get_bool("holiday_calendar_sync_enabled", session, settings, True):
        return SyncResult("disabled")
    try:
        text = fetch(get_str("holiday_calendar_url", session, settings, ""))
    except Exception as exc:
        # One bad day is not worth an alert: the saved dates and the built-in rules still apply.
        stale = _is_stale(get_str(LAST_OK_KEY, session, settings, ""), now)
        return SyncResult("fetch_failed", reason=str(exc)[:300], alert=stale)

    events = parse_federal_calendar(text)
    problem = federal_calendar_problem(events, now.year)
    if problem:
        return SyncResult("rejected", reason=problem, alert=True)

    keep: dict[date, str] = {d: n for d, n in events.items() if d.year >= now.year}
    value = ",".join(d.isoformat() for d in sorted(keep))
    previous, _ = parse_date_list(get_str(SYNCED_KEY, session, settings, ""))
    new_dates = {
        d.isoformat(): name for d, name in sorted(keep.items())
        if d >= now.date() and d not in previous and d not in holidays_for_year(d.year)
    }
    if value != get_str(SYNCED_KEY, session, settings, ""):
        set_config_value(session, SYNCED_KEY, value, updated_by=_UPDATED_BY)
    set_config_value(session, LAST_OK_KEY, now.astimezone(timezone.utc).isoformat(), updated_by=_UPDATED_BY)
    # A date the rules do not know changes the calling days, so a person is told.
    return SyncResult("ok", alert=bool(new_dates), new_dates=new_dates)


def unreadable_extra_dates(session: Session, settings: Any) -> list[str]:
    """Typos in the manual list (possible when it is written without the Settings page)."""
    return parse_date_list(get_str(EXTRA_KEY, session, settings, ""))[1]
