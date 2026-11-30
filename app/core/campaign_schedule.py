"""
Campaign active-window enforcement.

Determines whether a campaign is currently within its configured calling
hours and days, and computes the next window-open moment when it is not.

The active window is evaluated in the **caller's local timezone**, read from
raw_payload_json['timezone'] on the most recent call_event for that contact.
Falls back to settings.default_timezone when no timezone is recorded.

Callers that place CALLS pass holidays=True, which also closes the window on call holidays (app/core/holidays.py,
spec/56). Texts and email leave it False.

Days use ISO weekday numbering: 0=Monday, 6=Sunday.

Window values are read from the app_config table first (runtime-editable via
the dashboard Settings page), falling back to Settings fields (.env), then
to the hard-coded defaults below.

Rescheduled calls land WINDOW_BUFFER_HOURS into the window (default: 1 hour)
so they avoid the very start of the window when infrastructure may not yet be
fully warmed up (e.g. Synthflow voice agent startup). The same constant is
reused by alerting.py's outbound-stall check as a post-wake grace period.

Configured via dashboard Settings page or .env:
  NEW_LEAD_ACTIVE_DAYS        — comma-separated weekday numbers (default: all days)
  NEW_LEAD_ACTIVE_START_HOUR  — 24-hour start of window (default: 8)
  NEW_LEAD_ACTIVE_END_HOUR    — 24-hour end of window, exclusive (default: 22)
  COLD_LEAD_ACTIVE_DAYS       — comma-separated weekday numbers (default: Mon–Fri)
  COLD_LEAD_ACTIVE_START_HOUR — 24-hour start of window (default: 8)
  COLD_LEAD_ACTIVE_END_HOUR   — 24-hour end of window, exclusive (default: 22)
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import Settings
from app.core.holidays import is_call_holiday, parse_date_list

logger = logging.getLogger(__name__)

# How many hours past the window start rescheduled calls are placed.
# Avoids the very edge of the window where Synthflow may silently drop
# calls if the voice agent is not yet fully active. Also reused by
# alerting.py as the outbound-stall alert's post-wake grace period.
WINDOW_BUFFER_HOURS = 1

# Normalise all known campaign name variants to a canonical key
_CAMPAIGN_KEY: dict[str, str] = {
    "new lead":  "new_lead",
    "new_lead":  "new_lead",
    "cold lead": "cold_lead",
    "cold_lead": "cold_lead",
}


# Legacy "US/..." aliases (what GHL/Synthflow send, e.g. 'US/Central' for ~7,000 leads) are
# missing from the slim tzdata in our containers, so ZoneInfo() rejected them and every lead
# fell back to the default zone with a warning. Map them to their canonical IANA names.
_TZ_ALIASES: dict[str, str] = {
    "us/central": "America/Chicago",
    "us/eastern": "America/New_York",
    "us/mountain": "America/Denver",
    "us/pacific": "America/Los_Angeles",
    "us/alaska": "America/Anchorage",
    "us/hawaii": "Pacific/Honolulu",
    "us/arizona": "America/Phoenix",
}


def canonical_timezone(tz_str: str) -> str:
    """Canonical IANA name for a timezone string (legacy US/* aliases mapped, whitespace
    stripped). Unknown strings are returned unchanged for the caller to validate."""
    cleaned = tz_str.strip()
    return _TZ_ALIASES.get(cleaned.lower(), cleaned)


def get_contact_timezone(session, contact_id: str, settings: Settings) -> str:
    """
    Look up the caller's IANA timezone from the most recent call_event for this contact.

    Reads raw_payload_json['timezone'] from the most recent call_event row.
    Validates the value is a real IANA timezone string using ZoneInfo.
    Falls back to settings.default_timezone if:
      - no call_event exists for the contact
      - raw_payload_json is missing or has no 'timezone' key
      - the value is not a valid IANA timezone identifier

    Never raises — always returns a usable timezone string.
    """
    from sqlalchemy import desc, select

    from app.models.call_event import CallEvent

    try:
        row = session.scalars(
            select(CallEvent)
            .where(CallEvent.contact_id == contact_id)
            .order_by(desc(CallEvent.created_at))
            .limit(1)
        ).first()

        if row and row.raw_payload_json:
            tz_str = row.raw_payload_json.get("timezone")
            if tz_str and isinstance(tz_str, str):
                tz_str = canonical_timezone(tz_str)
                ZoneInfo(tz_str)  # raises ZoneInfoNotFoundError if not a valid IANA name
                logger.debug(
                    "get_contact_timezone | contact_id=%s tz=%s", contact_id, tz_str
                )
                return tz_str
    except ZoneInfoNotFoundError:
        logger.warning(
            "get_contact_timezone: unrecognised timezone %r for contact_id=%s — "
            "falling back to %s",
            (row.raw_payload_json or {}).get("timezone") if row else None,
            contact_id,
            settings.default_timezone,
        )
    except Exception:
        logger.warning(
            "get_contact_timezone: unexpected error for contact_id=%s — "
            "falling back to %s",
            contact_id,
            settings.default_timezone,
            exc_info=True,
        )

    return settings.default_timezone


def _get_window(
    campaign_name: str,
    settings: Settings,
    session=None,
) -> tuple[set[int], int, int]:
    """
    Return (active_days_set, start_hour, end_hour) for the campaign.

    Reads from app_config DB table when session is provided (DB-first).
    Falls back to settings fields (.env) when DB row is absent.
    """
    from app.core.app_config import get_int, get_str

    key = _CAMPAIGN_KEY.get((campaign_name or "").strip().lower(), "new_lead")

    if session is not None:
        if key == "cold_lead":
            days_str = get_str("cold_lead_active_days", session, settings, "0,1,2,3,4")
            start = get_int("cold_lead_active_start_hour", session, settings, 8)
            end = get_int("cold_lead_active_end_hour", session, settings, 22)
        else:
            days_str = get_str("new_lead_active_days", session, settings, "0,1,2,3,4,5,6")
            start = get_int("new_lead_active_start_hour", session, settings, 8)
            end = get_int("new_lead_active_end_hour", session, settings, 22)
        return _parse_days(days_str), start, end

    # No session — fall back directly to settings fields
    if key == "cold_lead":
        days = _parse_days(settings.cold_lead_active_days)
        return days, settings.cold_lead_active_start_hour, settings.cold_lead_active_end_hour
    else:
        days = _parse_days(settings.new_lead_active_days)
        return days, settings.new_lead_active_start_hour, settings.new_lead_active_end_hour


def _parse_days(days_str: str) -> set[int]:
    """Parse a comma-separated weekday string into a set of integers."""
    result = set()
    for part in days_str.split(","):
        part = part.strip()
        if part:
            result.add(int(part))
    return result


ADDED_DATE_KEYS = ("holiday_call_pause_extra_dates", "holiday_call_pause_synced_dates")


def call_closed_checker(settings: Settings, session=None) -> Callable[[date], bool] | None:
    """spec/56. A "is this date closed to calls?" test, or None when the holiday pause is switched off.
    Reads the switch and the added dates once. Never goes to the network."""
    if session is None:
        if not getattr(settings, "holiday_call_pause_enabled", True):
            return None
        values = [getattr(settings, key, "") for key in ADDED_DATE_KEYS]
    else:
        from app.core.app_config import get_bool, get_str

        if not get_bool("holiday_call_pause_enabled", session, settings, True):
            return None
        values = [get_str(key, session, settings, "") for key in ADDED_DATE_KEYS]
    added: set[date] = set()
    for key, value in zip(ADDED_DATE_KEYS, values, strict=True):
        dates, invalid = parse_date_list(value if isinstance(value, str) else "")
        added.update(dates)
        if invalid:
            logger.warning("call_closed_checker: %s has unreadable entries, ignored: %s", key, invalid)
    frozen = frozenset(added)
    return lambda day: is_call_holiday(day, frozen)


def is_campaign_active(
    campaign_name: str,
    now: datetime,
    settings: Settings,
    contact_tz: str | None = None,
    session=None,
    *,
    holidays: bool = False,
) -> bool:
    """
    Return True if the campaign is within its active window at `now`.

    `now` may be naive or timezone-aware; it is converted to the caller's
    local timezone (contact_tz) before comparing against configured hours.
    Falls back to settings.default_timezone when contact_tz is None.

    When session is provided, window settings are read from the app_config DB
    table (runtime-editable) before falling back to Settings/.env values.

    Active window is [start_hour, end_hour) — start inclusive, end exclusive.
    For example, start=8 end=22 means calls are allowed from 08:00 to 21:59.
    """
    tz = ZoneInfo(contact_tz or settings.default_timezone)
    local_now = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    active_days, start_hour, end_hour = _get_window(campaign_name, settings, session)
    weekday = local_now.weekday()  # 0=Monday, 6=Sunday
    closed = call_closed_checker(settings, session) if holidays else None
    if closed and closed(local_now.date()):
        return False
    return weekday in active_days and start_hour <= local_now.hour < end_hour


def next_active_window_start(
    campaign_name: str,
    now: datetime,
    settings: Settings,
    contact_tz: str | None = None,
    session=None,
    *,
    holidays: bool = False,
) -> datetime:
    """
    Return the earliest datetime >= now when the campaign window opens.

    If `now` is already within the active window, returns `now` unchanged.
    Otherwise returns the start of the next open window (start_hour on the
    nearest active day) in the caller's local timezone (contact_tz).
    Falls back to settings.default_timezone when contact_tz is None.

    When session is provided, window settings are read from the app_config DB
    table (runtime-editable) before falling back to Settings/.env values.

    The returned datetime is timezone-aware.
    """
    tz = ZoneInfo(contact_tz or settings.default_timezone)
    local_now = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    active_days, start_hour, end_hour = _get_window(campaign_name, settings, session)

    # Buffered start: land WINDOW_BUFFER_HOURS into the window, capped at end_hour - 1.
    buffered_start = min(start_hour + WINDOW_BUFFER_HOURS, end_hour - 1)

    closed = call_closed_checker(settings, session) if holidays else None

    def _open_day(moment: datetime) -> bool:
        return moment.weekday() in active_days and not (closed and closed(moment.date()))

    # Already active — return unchanged (don't shift mid-window calls)
    if _open_day(local_now) and start_hour <= local_now.hour < end_hour:
        return local_now

    # Same day, before the window opens
    if _open_day(local_now) and local_now.hour < start_hour:
        return local_now.replace(hour=buffered_start, minute=0, second=0, microsecond=0)

    # Past end of window (or inactive day) — advance to next active day at buffered_start
    candidate = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(366):  # extra dates can close a long stretch; a year is far more than any real closure
        candidate = candidate + timedelta(days=1)
        if _open_day(candidate):
            return candidate.replace(hour=buffered_start, minute=0, second=0, microsecond=0)

    # Fallback: should not reach here when active_days is non-empty
    logger.error(
        "next_active_window_start: no active day found in the next year | campaign=%s",
        campaign_name,
    )
    return local_now + timedelta(days=1)


def current_window_start(
    campaign_name: str,
    now: datetime,
    settings: Settings,
    contact_tz: str | None = None,
    session=None,
    *,
    holidays: bool = False,
) -> datetime | None:
    """
    Return when *today's* active window opened (start_hour, local time), if
    `now` is currently inside it. Returns None if the campaign is not
    currently active.

    Used to clamp stall-detection lookbacks so they don't reach back across
    an overnight or weekend sleep period the campaign was never awake for —
    unlike `next_active_window_start`, which answers "when does the next
    window open" (and returns `now` unchanged if already active), this
    answers "when did the current window begin."
    """
    tz = ZoneInfo(contact_tz or settings.default_timezone)
    local_now = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    active_days, start_hour, end_hour = _get_window(campaign_name, settings, session)

    if local_now.weekday() not in active_days or not (start_hour <= local_now.hour < end_hour):
        return None
    closed = call_closed_checker(settings, session) if holidays else None
    if closed and closed(local_now.date()):
        return None

    return local_now.replace(hour=start_hour, minute=0, second=0, microsecond=0)
