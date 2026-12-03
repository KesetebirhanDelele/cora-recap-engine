"""
The staff block the GHL shared voice agent gets on each New Lead call (spec/57 C5). Pure, no I/O.

It carries every team's weekly shifts (so the agent can decide with the current time when a caller asks for a person
during the call) and one "At call start" line (for when it cannot tell the time), e.g.

    Shifts (Central):
    Admissions: Rose Mon-Fri 9a-5p.
    IPBC/payments: Taiwo Mon-Fri 9a-5p.
    Support: Balakrishna Mon-Fri 4:30a-12:30p; Farhat Mon-Fri 2p-10p; Balamurali Mon-Fri 6p-2a, Sat 9a-1a.
    At call start (Mon 12:15 PM) on shift: Rose, Taiwo, Balakrishna.

Names and support shifts come from the dashboard settings; Admissions and IPBC/payments hours are Monday to Friday,
9 to 5 Central (app/core/staff_availability.py). Every person on shift can take a live transfer or a callback on this
agent (Kes, 2026-12-02); the Synthflow callback-only rules do not apply here and are not changed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core.staff_availability import TIMEZONE, parse_people, parse_roster, status

# A person counts as on shift at call start only with at least this long left (the script tells the agent the same).
MIN_REMAINING = timedelta(minutes=15)

_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# What the team calls each other, where the dashboard holds the long form (Kes: "Rose is admissions").
_SHORT_NAMES = {"roselen": "Rose"}
_ADMISSIONS_DEFAULT = "Rose"
_PAYMENTS_DEFAULT = "Taiwo"


def _short(name: str) -> str:
    first = str(name or "").strip().split(" ")[0]
    return _SHORT_NAMES.get(first.lower(), first)


def format_time(hhmm: str) -> str:
    """'09:00' -> '9a', '12:30' -> '12:30p', '00:00' -> '12a', '24:00' -> '12a'."""
    hour, minute = (int(p) for p in str(hhmm).split(":")[:2])
    hour %= 24
    suffix = "a" if hour < 12 else "p"
    return f"{hour % 12 or 12}{'' if minute == 0 else f':{minute:02d}'}{suffix}"


def format_days(days: list[int]) -> str:
    """ISO numbers (0 = Monday) -> 'Mon-Fri', 'Sat', 'Mon,Wed,Fri'."""
    ordered = sorted({int(d) for d in days if 0 <= int(d) <= 6})
    parts: list[str] = []
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        run = ordered[i:j + 1]
        if len(run) >= 3:
            parts.append(f"{_DAY_NAMES[run[0]]}-{_DAY_NAMES[run[-1]]}")
        else:
            parts.extend(_DAY_NAMES[d] for d in run)
        i = j + 1
    return ",".join(parts)


def _by_person(entries: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """One group per person, in the order the dashboard lists them."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        name = _short(e.get("name", ""))
        if name:
            groups.setdefault(name, []).append(e)
    return list(groups.items())


def _person_text(name: str, shifts: list[dict[str, Any]]) -> str:
    spans = ", ".join(
        f"{format_days(e['days'])} {format_time(e['shift_start'])}-{format_time(e['shift_end'])}" for e in shifts
    )
    return f"{name} {spans}"


def _on_shift(name: str, shifts: list[dict[str, Any]], now: datetime) -> bool:
    """On shift now with at least MIN_REMAINING left. (A shift's end minute is outside it, so "15 minutes left" means
    still on shift 14 minutes from now.)"""
    active_now, _ = status(shifts, now)
    active_later, _ = status(shifts, now + MIN_REMAINING - timedelta(minutes=1))
    return bool(active_now) and bool(active_later)


def staff_block(
    now: datetime, admissions_raw: str | None, payments_raw: str | None, roster_raw: str | None,
) -> str:
    """The `{{STAFF}}` text. Never raises on a missing or malformed setting: a team with no usable schedule says so, and
    the agent then books a callback instead of transferring."""
    aware = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    local = aware.astimezone(ZoneInfo(TIMEZONE))
    clock = f"{local.strftime('%a')} {local.strftime('%I:%M %p').lstrip('0')}"
    teams = (
        ("Admissions", parse_people(admissions_raw, _ADMISSIONS_DEFAULT)),
        ("IPBC/payments", parse_people(payments_raw, _PAYMENTS_DEFAULT)),
        ("Support", parse_roster(roster_raw)),
    )
    lines = ["Shifts (Central):"]
    on: list[str] = []
    for label, entries in teams:
        people = _by_person(entries)
        if not people:
            lines.append(f"{label}: schedule unknown.")
            continue
        lines.append(f"{label}: " + "; ".join(_person_text(n, s) for n, s in people) + ".")
        on.extend(n for n, s in people if _on_shift(n, s, aware) and n not in on)
    lines.append(f"At call start ({clock}) on shift: {', '.join(on) or 'nobody'}.")
    return "\n".join(lines)
