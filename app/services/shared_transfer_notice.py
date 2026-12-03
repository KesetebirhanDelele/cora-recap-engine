"""
Email the staff member a shared voice agent call was transferred to, and remind them once (spec/57 C7).

One `shared_transfer_notice` job per stage: "first" is scheduled when the "check transfer" task is created; once that
email has gone out it schedules "reminder". The reminder reads the task in GHL first: completed or removed means
nothing more is sent. A failed send or a failed read is retried a few times and then raised as one warning. Nothing is
sent while Cora is in shadow mode or GHL writes are off.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import callback_followup as cf
from app.core import shared_transfer_notice as rules
from app.core import shared_voice_actions as sva
from app.core import staff_availability as sa
from app.models.call_event import CallEvent
from app.models.scheduled_job import ScheduledJob

logger = logging.getLogger(__name__)

JOB_TYPE = "shared_transfer_notice"
FIRST, REMINDER = "first", "reminder"
SEND_RETRY, SEND_ATTEMPTS = timedelta(minutes=10), 3
READ_RETRY, READ_ATTEMPTS = timedelta(minutes=30), 6


@dataclass
class NoticeOutcome:
    # sent | retry | failed | completed | task_gone | nothing_to_do
    status: str
    reasons: list[str] = field(default_factory=list)


def _config(session: Session, settings: Any, key: str) -> str | None:
    from app.core.app_config import get_config_value

    try:
        return get_config_value(key, session, settings, None)
    except Exception:  # noqa: BLE001 - the built-in staff list and office hours are the fallback
        return None


def _schedule(session: Session, call_event_id: str, run_at: datetime, payload: dict) -> None:
    from app.worker.scheduler import schedule_job

    schedule_job(session=session, job_type=JOB_TYPE, entity_type="call", entity_id=call_event_id, run_at=run_at,
                 payload=payload)


def schedule_first_notice(session: Session, settings: Any, call_event: Any, *, ghl_contact_id: str, task_id: str,
                          task_title: str, phone: str, now: datetime | None = None) -> bool:
    """Queue the email for a call whose transfer task was just created. False when there is nobody to email or it is
    already queued. The caller commits."""
    outcome = sva.outcome_of(call_event.raw_payload_json)
    if sva.followup_reason(call_event.detected_intent, outcome) != sva.TRANSFER_ATTEMPTED:
        return False
    directory = cf.parse_directory(_config(session, settings, "staff_directory"))
    person = sva.transfer_staff(outcome["transfers"][-1], directory)
    if person is None or not person.get("email"):
        logger.warning("shared transfer notice: no staff email for the transfer action | call_event_id=%s", call_event.id)
        return False
    existing = session.scalars(select(ScheduledJob.id).where(
        ScheduledJob.job_type == JOB_TYPE, ScheduledJob.entity_id == call_event.id)).first()
    if existing is not None:
        return False
    _schedule(session, call_event.id, now or datetime.now(timezone.utc), {
        "call_event_id": call_event.id, "stage": FIRST, "attempt": 0, "staff_key": person["key"],
        "ghl_contact_id": ghl_contact_id, "task_id": task_id or "", "task_title": task_title, "phone": phone or "",
    })
    return True


def run_notice(session: Session, settings: Any, payload: dict, *, ghl: Any, now: datetime | None = None,
               send: Callable[[list[str], str, str], None] | None = None) -> NoticeOutcome:
    """Do one stage. Schedules whatever comes next in the caller's transaction."""
    now = now or datetime.now(timezone.utc)
    call_event_id = str(payload.get("call_event_id") or "")
    stage = payload.get("stage") or FIRST
    attempt = int(payload.get("attempt") or 0)
    event = session.get(CallEvent, call_event_id) if call_event_id else None
    directory = cf.parse_directory(_config(session, settings, "staff_directory"))
    person = next((p for p in directory if p.get("key") == payload.get("staff_key")), None)
    if event is None or person is None or not person.get("email"):
        return NoticeOutcome("nothing_to_do", ["call_or_staff_missing"])

    if stage == REMINDER:
        try:
            tasks = ghl.list_contact_tasks(str(payload.get("ghl_contact_id") or ""))
        except Exception as exc:  # noqa: BLE001 - an unreadable task is not an open task
            code = f"task_read:{type(exc).__name__}"
            if attempt + 1 >= READ_ATTEMPTS:
                return NoticeOutcome("failed", [code])
            _schedule(session, call_event_id, now + READ_RETRY, {**payload, "attempt": attempt + 1})
            return NoticeOutcome("retry", [code])
        task = rules.find_task(tasks, task_id=str(payload.get("task_id") or ""),
                               title=str(payload.get("task_title") or ""))
        if task is None:
            return NoticeOutcome("task_gone")
        if task.get("completed"):
            return NoticeOutcome("completed")

    outcome = sva.outcome_of(event.raw_payload_json)
    booking = outcome.get("booking")
    subject, body = rules.build_email(
        reminder=stage == REMINDER, person_name=person["name"], lead_name=event.lead_name or "",
        phone=str(payload.get("phone") or ""), task_title=str(payload.get("task_title") or ""),
        called_at=event.start_time_utc or event.created_at,
        booking_line="" if booking == sva.BOOKING_NONE else sva.booking_line(outcome, directory),
    )
    try:
        (send or _smtp(settings))([person["email"]], subject, body)
    except Exception as exc:  # noqa: BLE001 - retried, then raised as an exception record
        code = f"send:{type(exc).__name__}"
        if attempt + 1 >= SEND_ATTEMPTS:
            return NoticeOutcome("failed", [code])
        _schedule(session, call_event_id, now + SEND_RETRY, {**payload, "attempt": attempt + 1})
        return NoticeOutcome("retry", [code])

    if stage == FIRST:
        roster = sa.parse_roster(_config(session, settings, "support_staff_roster"))
        due = rules.reminder_due(now, rules.shifts_for(person, roster))
        _schedule(session, call_event_id, due, {**payload, "stage": REMINDER, "attempt": 0})
    return NoticeOutcome("sent", [str(stage)])


def _smtp(settings: Any) -> Callable[[list[str], str, str], None]:
    def send(to: list[str], subject: str, body: str) -> None:
        from app.services.alerting import _smtp_send, system_alert_headers

        _smtp_send(settings, to, subject, body, log_label=JOB_TYPE, raise_on_failure=True,
                   extra_headers=system_alert_headers(JOB_TYPE, "info", "active"))

    return send
