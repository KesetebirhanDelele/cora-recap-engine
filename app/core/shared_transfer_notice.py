"""
Telling the staff member about a transfer from the GHL shared voice agent (spec/57 C7). Pure rules and wording.

GHL cannot say whether a transfer was answered, so the person who was rung is emailed and confirms by completing the
"check transfer" task. If the task is still open after one working hour of that person's own shift, one reminder goes
out, and never more (Kes, 2026-12-03). Admissions and IPBC/payments work Monday to Friday 9 to 5 Central; support
people follow the dashboard's `support_staff_roster`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.core import staff_availability as sa

REMINDER_AFTER_MINUTES = 60
_SEARCH_LIMIT = timedelta(days=14)


def shifts_for(person: dict[str, Any], roster: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The weekly shifts of one staff-directory person. Support people come from the roster (matched on first name);
    everyone else, and anyone the roster does not hold, works office hours."""
    first = str(person.get("name") or "").strip().split(" ")[0].lower()
    if person.get("kind") == "support":
        own = [e for e in roster if str(e.get("name") or "").strip().split(" ")[0].lower() == first]
        if own:
            return own
    return [{"name": first or "staff", "ghl_id": first or "staff", "days": sa.OFFICE_DAYS,
             "shift_start": sa.OFFICE_START, "shift_end": sa.OFFICE_END}]


def reminder_due(sent_at: datetime, shifts: list[dict[str, Any]], minutes: int = REMINDER_AFTER_MINUTES) -> datetime:
    """The moment at which `minutes` of this person's working time have passed since `sent_at`."""
    moment = (sent_at if sent_at.tzinfo else sent_at.replace(tzinfo=timezone.utc)).replace(second=0, microsecond=0)
    limit = moment + _SEARCH_LIMIT
    worked = 0
    while worked < minutes and moment < limit:
        if sa.status(shifts, moment)[0]:
            worked += 1
        moment += timedelta(minutes=1)
    return moment.astimezone(timezone.utc)


def find_task(tasks: Any, *, task_id: str, title: str) -> dict[str, Any] | None:
    """The task among a contact's GHL tasks: by id when Cora has it, otherwise by its exact title. None = not there."""
    rows = [t for t in tasks if isinstance(t, dict)] if isinstance(tasks, list) else []
    if task_id:
        return next((t for t in rows if str(t.get("id") or t.get("_id") or "") == task_id), None)
    same = [t for t in rows if str(t.get("title") or "") == title]
    open_ones = [t for t in same if not t.get("completed")]
    return (open_ones or same or [None])[0]


def build_email(*, reminder: bool, person_name: str, lead_name: str, phone: str, task_title: str,
                called_at: datetime | None, booking_line: str) -> tuple[str, str]:
    """(subject, plain-text body) for the staff member who was rung."""
    who = (lead_name or "").strip() or "a lead"
    first = str(person_name or "").strip().split(" ")[0] or "there"
    when = ""
    if called_at is not None:
        at = called_at if called_at.tzinfo else called_at.replace(tzinfo=timezone.utc)
        when = " on " + at.astimezone(ZoneInfo(sa.TIMEZONE)).strftime("%A %b %d at %I:%M %p Central").replace(" 0", " ")
    subject = (f"Reminder: the transfer from {who} is still open" if reminder
               else f"Did you get the transfer from {who}?")
    lines = [f"Hi {first},", ""]
    if reminder:
        lines += ["The task for this transfer is still open.", ""]
    lines += [
        f"Cora's AI assistant tried to transfer {who}, {phone or 'phone not on file'}, to you{when}.",
        "",
        "If you spoke with them, mark the task complete in GHL.",
        "If not, please call them back today, then mark it complete.",
        "",
        f"Task: {task_title}",
    ]
    if booking_line:
        lines.append(booking_line)
    lines += ["", "Sent automatically by Cora."]
    return subject, "\n".join(lines)
