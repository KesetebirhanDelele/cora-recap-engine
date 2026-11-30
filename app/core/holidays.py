"""
Holiday call pause - pure date rules, no I/O (spec/56).

No outbound calls on US federal holidays, Christmas Eve or New Year's Eve. Texts and email are not affected.
Three sources, each of which can only ADD closed dates: these built-in rules; the official federal calendar saved daily
by app/services/holiday_calendar_sync.py; and the dates typed into the `holiday_call_pause_extra_dates` setting.

A fixed-date holiday that falls on a weekend pauses BOTH the date itself and the federal observed day
(Saturday -> the Friday before, Sunday -> the Monday after). Inauguration Day (Washington DC only) is not included.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from functools import lru_cache

# (month, day): New Year's Day, Juneteenth, Independence Day, Veterans Day, Christmas Day
_FIXED_FEDERAL = ((1, 1), (6, 19), (7, 4), (11, 11), (12, 25))
# Not federal holidays; added by Ali 2026-11-28. No observed-day shift.
_EXTRA = ((12, 24), (12, 31))


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=16)
def holidays_for_year(year: int) -> frozenset[date]:
    """Every no-call date that falls inside calendar year `year`."""
    days = {
        _nth_weekday(year, 1, 0, 3),    # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),    # Washington's Birthday
        _last_weekday(year, 5, 0),      # Memorial Day
        _nth_weekday(year, 9, 0, 1),    # Labor Day
        _nth_weekday(year, 10, 0, 2),   # Columbus Day
        _nth_weekday(year, 11, 3, 4),   # Thanksgiving
    }
    days.update(date(year, m, d) for m, d in _EXTRA)
    # The neighbouring years matter: 1 January on a Saturday is observed on 31 December of the year before.
    for y in (year - 1, year, year + 1):
        for m, d in _FIXED_FEDERAL:
            actual = date(y, m, d)
            days.update(x for x in (actual, _observed(actual)) if x.year == year)
    return frozenset(days)


def is_call_holiday(day: date, added: frozenset[date] = frozenset()) -> bool:
    """`added` = extra and synced dates. It can close a day but never reopen one the rules close."""
    return day in added or day in holidays_for_year(day.year)


def parse_date_list(value: str | None) -> tuple[frozenset[date], list[str]]:
    """Comma-separated YYYY-MM-DD. Returns (dates, entries that could not be read)."""
    dates: set[date] = set()
    invalid: list[str] = []
    for part in (value or "").split(","):
        entry = part.strip()
        if not entry:
            continue
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry):
                raise ValueError(entry)
            dates.add(date.fromisoformat(entry))
        except ValueError:
            invalid.append(entry)
    return frozenset(dates), invalid


def parse_federal_calendar(ics: str) -> dict[date, str]:
    """{date: name} for the all-day events of OPM's holidays.ics. Inauguration Day (Washington DC only) is left out."""
    events: dict[date, str] = {}
    unfolded = ics.replace("\r\n", "\n").replace("\n ", "")  # iCalendar wraps long lines with a leading space
    for block in unfolded.split("BEGIN:VEVENT")[1:]:
        start = re.search(r"^DTSTART[^:\n]*:(\d{8})$", block, re.MULTILINE)
        name = re.search(r"^SUMMARY[^:\n]*:(.*)$", block, re.MULTILINE)
        if not start or not name:
            continue
        title = name.group(1).strip().replace("\\,", ",")
        if "inauguration" in title.lower():
            continue
        raw = start.group(1)
        try:
            events[date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))] = title
        except ValueError:
            continue
    return events


# A real year has 10 to 12 federal holidays. Outside the range below, or with too many dates the rules do not know,
# the download is treated as broken: accepting it could silently stop calling for weeks.
_MIN_PER_YEAR, _MAX_PER_YEAR, _MAX_UNKNOWN_PER_YEAR = 10, 15, 3


def federal_calendar_problem(events: dict[date, str], current_year: int) -> str | None:
    """Why a downloaded calendar must not be used, or None when it looks right."""
    years = sorted({d.year for d in events if d.year >= current_year})
    if current_year not in years:
        return f"no holidays for {current_year}"
    for year in years:
        in_year = [d for d in events if d.year == year]
        # The newest published year may be short; the current year never is.
        too_few = len(in_year) < _MIN_PER_YEAR and (year == current_year or year != years[-1])
        if too_few or len(in_year) > _MAX_PER_YEAR:
            return f"{len(in_year)} holidays listed for {year}"
        unknown = [d for d in in_year if d not in holidays_for_year(year)]
        if len(unknown) > _MAX_UNKNOWN_PER_YEAR:
            return f"{len(unknown)} dates in {year} do not match the built-in federal rules"
    return None
