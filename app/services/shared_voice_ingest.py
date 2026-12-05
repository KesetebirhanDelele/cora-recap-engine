"""
After-call reader for the GHL shared voice agent (spec/57, chunk C6).

For each call handed to GHL (a `shared_voice_handoffs` row), find the Voice AI call log GHL made afterwards, attach its
id to the row (unique: one call log per handoff, ever), and schedule Cora's normal `process_call_event` job with a
Synthflow-shaped payload built from the log. From there Cora's existing processing (analysis, voicemail tiers, tasks,
alerts, reports, caps) runs unchanged.

Safe to rerun and under several workers: the call id is claimed on the handoff row under a unique constraint, and the
`process_call_event` job is scheduled in the same transaction as the claim, so a crash can neither lose a call nor
process it twice. Results can arrive up to a day late (GHL holds a second call for the same contact), so a missing call
log is "wait and look again", never a failure, until MAX_WAIT.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core import shared_voice_actions as sva
from app.core.shared_voice_result import (
    MAX_WAIT,
    build_call_payload,
    build_unanswered_payload,
    find_call_log,
    find_unanswered_call,
    next_delay_seconds,
)
from app.models.scheduled_job import ScheduledJob
from app.models.shared_voice_handoff import SharedVoiceHandoff

logger = logging.getLogger(__name__)

INGEST_JOB_TYPE = "ingest_shared_voice_call"
FIRST_LOOK_DELAY_SECONDS = 180
# How long after the call a booking whose appointment cannot be READ is looked up again before staff are asked to check.
APPOINTMENT_READ_WAIT = timedelta(minutes=30)

_LIVE_JOB_STATUSES = ("pending", "claimed", "running", "completed")


@dataclass
class IngestOutcome:
    # ingested | already | waiting | gave_up | not_dialable | not_handed | missing_handoff
    status: str
    call_id: str = ""
    delay_seconds: int = 0                       # for 'waiting': how long until the next look
    reasons: list[str] = field(default_factory=list)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ensure_ingest_job(session: Session, row: SharedVoiceHandoff, now: datetime | None = None) -> bool:
    """Make sure one reader job exists for this handoff. Idempotent; the caller commits. True when a job was created.

    Called from the handoff in the same transaction that records it as handed off, so a handed-off call always has a
    reader coming. If the job was lost anyway, the next replay of the dial job schedules it again."""
    from app.worker.scheduler import schedule_job

    existing = session.scalars(
        select(ScheduledJob.id).where(
            ScheduledJob.job_type == INGEST_JOB_TYPE,
            ScheduledJob.entity_id == row.job_id,
            ScheduledJob.status.in_(_LIVE_JOB_STATUSES),
        )
    ).first()
    if existing is not None:
        return False
    now = now or datetime.now(timezone.utc)
    schedule_job(
        session=session, job_type=INGEST_JOB_TYPE, entity_type="handoff", entity_id=row.job_id,
        run_at=now + timedelta(seconds=FIRST_LOOK_DELAY_SECONDS),
        payload={"handoff_job_id": row.job_id, "attempt": 0},
    )
    return True


def ingest_handoff_result(
    session: Session, client, handoff_job_id: str, *, now: datetime | None = None, attempt: int = 0, agent_id: str = "",
    conversations_client=None, callable_regions: frozenset[str] | None = None,
) -> IngestOutcome:
    """Look for the call GHL made for this handoff and, if it is there, hand it to Cora's call processing.

    A call that connected has a Voice AI call log. A call that never connected (failed, busy, no answer) has none, only
    a call record in the contact's conversation, read with `conversations_client` (the conversations-scoped token).
    Without that client, unanswered calls stay unread until the 36-hour warning, as before."""
    now = now or datetime.now(timezone.utc)
    row = session.scalars(
        select(SharedVoiceHandoff).where(SharedVoiceHandoff.job_id == handoff_job_id)
    ).first()
    if row is None:
        return IngestOutcome("missing_handoff", reasons=["no_handoff_row"])
    if row.status != "handed_to_ghl":
        return IngestOutcome("not_handed", reasons=[f"status_{row.status}"])
    if row.ghl_call_id:
        return IngestOutcome("already", call_id=row.ghl_call_id)

    written = _aware(row.written_at) or _aware(row.created_at) or now
    aged_out = now - written > MAX_WAIT

    try:
        logs = client.list_voice_call_logs(page_size=20, contact_id=row.contact_id)
    except GHLError as exc:
        # Cannot read GHL right now: that is not "no call". Look again, and only give up when it has been too long.
        code = f"GHLError:{getattr(exc, 'status_code', None)}"
        if aged_out:
            return _give_up(session, row, f"{code}_36h")
        return IngestOutcome("waiting", delay_seconds=next_delay_seconds(attempt), reasons=[code])

    taken = set(session.scalars(
        select(SharedVoiceHandoff.ghl_call_id).where(SharedVoiceHandoff.ghl_call_id.is_not(None))
    ))
    log = find_call_log(logs, since=written, taken_ids=taken, agent_id=agent_id)
    if log is None:
        unanswered = _find_unanswered(conversations_client, row.contact_id, since=written, now=now, taken=taken)
        if unanswered is not None:
            return _record_unanswered(session, client, row, unanswered, now=now)
        why = _not_dialable(session, row, callable_regions)
        if why:
            # GHL refuses such a number before dialing and leaves nothing to read (Kes, 2026-12-05): no result will
            # ever come, so stop waiting now. Recorded on the row; no alert.
            row.error, row.result_at = f"not_dialable:{why}"[:200], now
            session.commit()
            logger.info("shared voice ingest: number GHL cannot dial, not waiting | job_id=%s reason=%s", row.job_id, why)
            return IngestOutcome("not_dialable", reasons=[why])
        if aged_out:
            return _give_up(session, row, "no_call_result_36h")
        return IngestOutcome("waiting", delay_seconds=next_delay_seconds(attempt), reasons=["no_call_log_yet"])

    cora_contact_id, campaign = _dial_context(session, row)
    cora_job = session.get(ScheduledJob, handoff_job_id)

    booking_ran, transfers = sva.parse_actions(log.get("executedCallActions"))
    appointments: list[dict] | None = []
    if booking_ran:
        started = _log_started(log) or written
        try:
            appointments = sva.match_appointments(
                client.list_contact_appointments(row.contact_id), call_started=started,
                duration_seconds=int(log.get("duration") or 0),
            )
        except GHLError as exc:
            code = f"appointments_GHLError:{getattr(exc, 'status_code', None)}"
            if now - started < APPOINTMENT_READ_WAIT:
                return IngestOutcome("waiting", delay_seconds=next_delay_seconds(attempt), reasons=[code])
            logger.warning("shared voice ingest: appointment not readable, staff will check | job_id=%s", handoff_job_id)
            appointments = None

    dial_phone = str((cora_job.payload_json or {}).get("phone_number") or "") if cora_job is not None else ""
    payload = build_call_payload(
        log, cora_contact_id=cora_contact_id, ghl_contact_id=row.contact_id, reference=row.reference,
        campaign_name=campaign or row.campaign_name or "New Lead",
        outcome=sva.build_outcome(booking_ran, appointments, transfers),
        phone=dial_phone or (cora_contact_id if cora_contact_id.startswith("+") else ""),
        lead_name=_lead_name(client, row.contact_id),
    )
    call_id = payload["call_id"]

    from app.worker.scheduler import schedule_job

    row.ghl_call_id = call_id
    row.result_at = now
    row.error = None
    try:
        # Claim and schedule in ONE transaction: both happen or neither does.
        schedule_job(
            session=session, job_type="process_call_event", entity_type="call", entity_id=call_id,
            run_at=now, payload=payload,
        )
        session.commit()
    except IntegrityError:
        session.rollback()          # another reader took this call log first
        return IngestOutcome("waiting", delay_seconds=60, reasons=["call_log_taken"])
    logger.info("shared voice ingest: call handed to processing | job_id=%s call_id=%s status=%s",
                handoff_job_id, call_id, payload["call_status"])
    return IngestOutcome("ingested", call_id=call_id)


def _dial_context(session: Session, row: SharedVoiceHandoff) -> tuple[str, str]:
    """(Cora's lead id, campaign name) from the dial job; the GHL contact id when the job is gone."""
    cora_job = session.get(ScheduledJob, row.job_id)
    cora_contact_id = str((cora_job.payload_json or {}).get("contact_id") or "") if cora_job is not None else ""
    if not cora_contact_id:
        logger.warning("shared voice ingest: dial job not found, using the GHL contact id | job_id=%s", row.job_id)
        cora_contact_id = row.contact_id
    campaign = str((cora_job.payload_json or {}).get("campaign_name") or "") if cora_job is not None else ""
    return cora_contact_id, campaign


def _not_dialable(session: Session, row: SharedVoiceHandoff, callable_regions: frozenset[str] | None) -> str:
    """The reason GHL cannot dial this handoff's number ('' when it can, or when the number is not known)."""
    from app.core.phone_region import not_dialable_reason, parse_allowed

    cora_job = session.get(ScheduledJob, row.job_id)
    payload = (cora_job.payload_json or {}) if cora_job is not None else {}
    phone = str(payload.get("phone_number") or "") or (
        str(payload.get("contact_id") or "") if str(payload.get("contact_id") or "").startswith("+") else "")
    if not phone:
        return ""
    return not_dialable_reason(phone, callable_regions if callable_regions is not None else parse_allowed(None))


def _find_unanswered(conversations_client, ghl_contact_id: str, *, since: datetime, now: datetime,
                     taken: set) -> dict | None:
    """The unanswered call record for this handoff, or None. A failed read is "not found": the reader looks again."""
    if conversations_client is None:
        return None
    try:
        messages: list[dict] = []
        for conv in conversations_client.get_conversations_by_contact(ghl_contact_id, limit=5):
            if conv.get("id"):
                messages.extend(conversations_client.get_conversation_messages(conv["id"], limit=30))
    except Exception as exc:  # noqa: BLE001 - unreadable conversation means "look again", never a lost call
        logger.warning("shared voice ingest: conversation not readable: %s", type(exc).__name__)
        return None
    return find_unanswered_call(messages, since=since, now=now, taken_ids=taken)


def _record_unanswered(session: Session, client, row: SharedVoiceHandoff, msg: dict, *, now: datetime) -> IngestOutcome:
    """Attach the unanswered call to the handoff and schedule Cora's call processing, in one transaction."""
    from app.worker.scheduler import schedule_job

    cora_contact_id, campaign = _dial_context(session, row)
    cora_job = session.get(ScheduledJob, row.job_id)
    dial_phone = str((cora_job.payload_json or {}).get("phone_number") or "") if cora_job is not None else ""
    payload = build_unanswered_payload(
        msg, cora_contact_id=cora_contact_id, ghl_contact_id=row.contact_id, reference=row.reference,
        campaign_name=campaign or row.campaign_name or "New Lead",
        phone=dial_phone or (cora_contact_id if cora_contact_id.startswith("+") else ""),
        lead_name=_lead_name(client, row.contact_id),
    )
    call_id = payload["call_id"]
    row.ghl_call_id = call_id
    row.result_at = now
    row.error = None
    try:
        schedule_job(session=session, job_type="process_call_event", entity_type="call", entity_id=call_id,
                     run_at=now, payload=payload)
        session.commit()
    except IntegrityError:
        session.rollback()
        return IngestOutcome("waiting", delay_seconds=60, reasons=["call_record_taken"])
    logger.info("shared voice ingest: unanswered call recorded | job_id=%s call_id=%s status=%s",
                row.job_id, call_id, payload["call_status"])
    return IngestOutcome("ingested", call_id=call_id, reasons=["unanswered_from_conversation"])


def _log_started(log: dict) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(log.get("createdAt") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return _aware(dt)


def _lead_name(client, ghl_contact_id: str) -> str:
    """The contact's name for tasks and reports. A convenience: any failure leaves it empty."""
    try:
        found = client.get_contact(ghl_contact_id)
        contact = found.get("contact", found)
        name = " ".join(str(contact.get(k) or "").strip() for k in ("firstName", "lastName")).strip()
        return name.title() if name and (name.islower() or name.isupper()) else name
    except Exception as exc:  # noqa: BLE001 - the call result matters more than the name
        logger.warning("shared voice ingest: contact name not read: %s", type(exc).__name__)
        return ""


def _give_up(session: Session, row: SharedVoiceHandoff, code: str) -> IngestOutcome:
    row.error = code[:200]
    session.commit()
    return IngestOutcome("gave_up", reasons=[code])
