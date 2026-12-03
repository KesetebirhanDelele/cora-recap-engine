"""
What happened on a GHL shared voice agent call: bookings and transfers (spec/57, chunk C7). Pure rules, no I/O.

GHL lists the actions a call ran in `executedCallActions` (actionType APPOINTMENT_BOOKING / CALL_TRANSFER, actionName,
executedAt; read from real calls 2026-12-03). It records NO success or failure, and its call summary once claimed a
transfer that nobody picked up. So:

  * a booking counts only when an appointment made during that call is found on the contact (`match_appointments`);
  * a transfer is only ever "attempted": the staff member who was rung gets a task to confirm or call back
    (Kes, 2026-12-03);
  * Cora never redials a lead with the AI because of a booking or a transfer, or because a request for a person or a
    booking went nowhere. A person follows up.

A stop request or a wrong number heard from the lead outranks everything here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

CENTRAL = "America/Chicago"        # GHL returns appointment times without an offset, in the account's Central time

BOOKING_ACTION = "APPOINTMENT_BOOKING"
TRANSFER_ACTION = "CALL_TRANSFER"

BOOKING_NONE, BOOKING_CONFIRMED, BOOKING_NOT_FOUND, BOOKING_UNVERIFIED = "none", "confirmed", "not_found", "unverified"

TRANSFER_ATTEMPTED = "transfer_attempted"
BOOKING_UNCONFIRMED = "booking_unconfirmed"
ASKED_NOT_CONNECTED = "asked_not_connected"

_STOP_INTENTS = ("do_not_call", "wrong_number")
_DEAD_APPOINTMENT = ("cancelled", "canceled", "noshow", "invalid")
# An appointment belongs to a call when it was created from just before the call started until shortly after it ended.
_BEFORE_CALL = timedelta(seconds=60)
_AFTER_CALL = timedelta(minutes=15)


def parse_actions(raw: Any) -> tuple[bool, list[str]]:
    """(a booking action ran, names of the transfer actions in the order they ran). Anything unreadable is ignored."""
    booking, transfers = False, []
    items = [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []
    for action in sorted(items, key=lambda a: str(a.get("executedAt") or "")):
        kind = str(action.get("actionType") or "").upper()
        if kind == BOOKING_ACTION:
            booking = True
        elif kind == TRANSFER_ACTION:
            transfers.append(str(action.get("actionName") or "").strip() or "transfer")
    return booking, transfers


def _when(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(CENTRAL))


def match_appointments(events: Any, *, call_started: datetime, duration_seconds: int) -> list[dict[str, str]]:
    """The live appointments of this contact that were created during the call. `events` is GHL's appointment list for
    the contact; cancelled, deleted and unreadable entries do not count."""
    floor = call_started - _BEFORE_CALL
    ceiling = call_started + timedelta(seconds=max(duration_seconds or 0, 0)) + _AFTER_CALL
    found = []
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get("deleted") is True:
            continue
        status = str(event.get("appointmentStatus") or event.get("appoinmentStatus") or "").lower()
        added = _when(event.get("dateAdded"))
        if status in _DEAD_APPOINTMENT or added is None or not floor <= added <= ceiling:
            continue
        start = _when(event.get("startTime"))
        found.append({
            "appointment_id": str(event.get("id") or ""), "calendar_id": str(event.get("calendarId") or ""),
            "start": start.isoformat() if start else "",
        })
    return found


def build_outcome(booking_ran: bool, appointments: list[dict[str, str]] | None, transfers: list[str]) -> dict[str, Any]:
    """The record stored on the call. `appointments` is None when GHL could not be read."""
    if not booking_ran:
        booking = BOOKING_NONE
    elif appointments is None:
        booking = BOOKING_UNVERIFIED
    else:
        booking = BOOKING_CONFIRMED if appointments else BOOKING_NOT_FOUND
    return {"booking": booking, "appointments": list(appointments or []), "transfers": list(transfers)}


def outcome_of(payload: Any) -> dict[str, Any]:
    """The stored outcome of a shared agent call. A record without one (read before C7) is rebuilt from the raw actions;
    its booking can only be 'unverified' because nobody looked for the appointment."""
    payload = payload if isinstance(payload, dict) else {}
    stored = payload.get("ghl_outcome")
    if isinstance(stored, dict) and stored.get("booking"):
        return {"booking": stored["booking"], "appointments": list(stored.get("appointments") or []),
                "transfers": list(stored.get("transfers") or [])}
    booking_ran, transfers = parse_actions(payload.get("ghl_executed_call_actions"))
    return build_outcome(booking_ran, None, transfers)


def booked_executed_actions(outcome: dict[str, Any]) -> list[dict[str, str]] | None:
    """For a CONFIRMED booking, the entry Cora's reports already count as a booking (`action_ghl_create_booking`)."""
    if outcome.get("booking") != BOOKING_CONFIRMED:
        return None
    return [{"name": "action_ghl_create_booking", "action_type": "ghl_booking_action_type", "status": "success"}]


def _result(intent: str, **entities: Any) -> dict[str, Any]:
    return {"intent": intent, "confidence": 0.95, "entities": {"datetime": None, "channel": None, **entities}}


def resolve_intent(words: dict[str, Any] | None, outcome: dict[str, Any]) -> dict[str, Any] | None:
    """The intent of a shared agent call from what the lead said (`words`) and what the call actually did. Every result
    that concerns a person or a booking carries the flag that stops an AI redial."""
    said = (words or {}).get("intent")
    if said in _STOP_INTENTS:
        return words
    if outcome.get("booking") == BOOKING_CONFIRMED:
        return _result("booked", booked=True)
    if outcome.get("transfers"):
        return _result("human_transfer_request", transfer_attempted=True)
    if outcome.get("booking") in (BOOKING_NOT_FOUND, BOOKING_UNVERIFIED):
        return _result("failed_booking", no_ai_redial=True)
    if said == "human_transfer_request":
        return _result("human_transfer_request", transfer_attempted=False, transfer_failed=True)
    if said == "failed_booking":
        return _result("failed_booking", no_ai_redial=True)
    return words


def followup_reason(detected_intent: str | None, outcome: dict[str, Any]) -> str | None:
    """Why a person must follow up on this call, or None."""
    if (detected_intent or "") in _STOP_INTENTS:
        return None                                  # asked not to be called, or not the person: no call-back task
    if outcome.get("transfers"):
        return TRANSFER_ATTEMPTED
    booking = outcome.get("booking")
    if booking in (BOOKING_NOT_FOUND, BOOKING_UNVERIFIED):
        return BOOKING_UNCONFIRMED
    if booking == BOOKING_CONFIRMED:
        return None
    if detected_intent == "human_transfer_request":
        return ASKED_NOT_CONNECTED
    if detected_intent == "failed_booking":
        return BOOKING_UNCONFIRMED
    return None


def transfer_staff(action_name: str, directory: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The staff member a transfer action rings, read from its name (e.g. 'admissions_transfer_roselen')."""
    tokens = {t for t in (action_name or "").lower().replace("-", "_").split("_") if t}
    for person in directory:
        if tokens & {str(a).lower() for a in person.get("aliases", [])}:
            return person
    return None


def _clock(value: datetime | str | None) -> str:
    dt = value if isinstance(value, datetime) else _when(value)
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(CENTRAL)).strftime("%A %b %d at %I:%M %p Central").replace(" 0", " ")


def booking_line(outcome: dict[str, Any], directory: list[dict[str, Any]]) -> str:
    booking = outcome.get("booking")
    if booking == BOOKING_CONFIRMED:
        parts = []
        for appt in outcome.get("appointments") or []:
            owner = next((p["name"] for p in directory if p.get("calendar_id") == appt.get("calendar_id")), "a staff")
            when = _clock(appt.get("start")) or "time not readable"
            parts.append(f"{when} on {owner}'s calendar")
        return "An appointment was booked on that call: " + "; ".join(parts) + "."
    if booking == BOOKING_NOT_FOUND:
        return "A booking was tried on that call, but no appointment was found on the contact."
    if booking == BOOKING_UNVERIFIED:
        return "A booking was tried on that call, but Cora could not check whether the appointment exists."
    return "No appointment was booked on that call."


def describe(reason: str, outcome: dict[str, Any], *, started: datetime | None, directory: list[dict[str, Any]]) -> str:
    """Plain-language 'what happened on the call' for the staff member."""
    when = _clock(started)
    parts = [f"Cora's AI assistant called them{' on ' + when if when else ''}."]
    if reason == TRANSFER_ATTEMPTED:
        rung = []
        for name in outcome.get("transfers") or []:
            person = transfer_staff(name, directory)
            rung.append(person["name"] if person else name)
        parts.append(f"The assistant tried to transfer the call to {', then '.join(rung)}. GHL does not tell Cora "
                     "whether the transfer was answered.")
    elif reason == ASKED_NOT_CONNECTED:
        parts.append("They asked to speak with a person and no transfer was tried.")
    parts.append(booking_line(outcome, directory))
    return " ".join(parts)


def build_task(reason: str, outcome: dict[str, Any], *, lead_name: str, phone: str, started: datetime | None,
               directory: list[dict[str, Any]], now: datetime | None = None) -> dict[str, str]:
    """Title / description / due date (now) of the staff task."""
    who = (lead_name or "").strip() or "the lead"
    if reason == TRANSFER_ATTEMPTED:
        title = f"CHECK TRANSFER: call {who} back if you did not speak with them"
        todo = "If you spoke with them, close this task. If not, please call them back today."
    elif reason == BOOKING_UNCONFIRMED:
        title = f"CALL BACK NOW: booking for {who} could not be confirmed"
        todo = "Please call them back today and agree a time."
    else:
        title = f"CALL BACK NOW: {who} asked for a human and was not connected"
        todo = "Please call them back today."
    description = (
        f"{who} ({phone or 'phone not on file'}). {describe(reason, outcome, started=started, directory=directory)} {todo} "
        "Check the call transcript for what they asked. Created automatically by Cora."
    )
    return {"title": title, "description": description,
            "due_date": (now or datetime.now(tz=timezone.utc)).isoformat()}
