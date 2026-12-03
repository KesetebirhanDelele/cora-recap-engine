"""
CRM worker jobs — runs on the `callbacks` RQ queue.

create_crm_task      — Creates a GHL follow-up task for a completed call.
send_student_summary — Delivers student recap to GHL when consent=YES.

Both jobs are:
  - Shadow-gated: no live GHL writes unless GHL_WRITE_MODE=live
  - Idempotent: task_events dedupe for create_crm_task; audit check for summary
  - Retry-safe: full claim/fail/exception lifecycle
  - Runs on the `callbacks` queue to isolate GHL write traffic
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from app.config import get_settings
from app.db import get_sync_session
from app.worker.claim import (
    claim_job,
    complete_job,
    fail_job,
    get_worker_id,
    mark_running,
    release_job_to_pending,
)
from app.worker.exceptions import create_exception

logger = logging.getLogger(__name__)


# ── Field ID resolution helper ────────────────────────────────────────────────

def _resolve_to_field_ids(
    ghl: "GHLClient",  # noqa: F821  (forward ref — imported inside job functions)
    field_updates: dict[str, str],
) -> dict[str, str]:
    """
    Convert a {field_label: value} dict to {field_uuid: value} for GHL writes.

    GHL's PUT /contacts/{id} requires the field UUID as the "id" key, not the
    human-readable label.  This fetches location-level field definitions
    (GET /locations/{id}/customFields) and resolves each label to its UUID.

    Fields whose labels cannot be matched are skipped with a warning so a
    single unmapped field never blocks the rest of the write batch.

    Requires the `locations/customFields.readonly` scope on the GHL Private
    Integration token.  If the fetch fails, returns an empty dict (the entire
    write call is safely skipped with a logged warning).
    """
    try:
        location_fields = ghl.get_location_fields()
    except Exception as exc:
        logger.warning(
            "_resolve_to_field_ids: location fields fetch failed — GHL writes skipped: %s",
            exc,
        )
        return {}

    resolved: dict[str, str] = {}
    for label, value in field_updates.items():
        from app.adapters.ghl import GHLClient  # local import avoids circular
        fid = GHLClient.resolve_field_id_from_location(label, location_fields)
        if fid:
            resolved[fid] = value
        else:
            logger.warning(
                "_resolve_to_field_ids: no field UUID found for label=%r — skipped",
                label,
            )
    return resolved


# ── Feature 2: CRM Task Creation ─────────────────────────────────────────────

def create_crm_task(job_id: str) -> None:
    """
    Analyse a completed call with AI and write all results to GHL.

    Path 1 — Voice call completed:
      1. Claim the job
      2. Load CallEvent; resolve phone from lead_state or raw_payload_json
      3. Dedupe: skip if TaskEvent with status='created' already exists
      4. Run generate_ghl_call_analysis() → rich structured output
      5. Update GHL contact fields (shadow-gated):
           Mark as Lead, AI Lead Assign To, Support Issue Ticket #3,
           AI Lead Classification, AI Campaign
      6. If create_task=yes → create GHL task with AI title/description/
           assignedTo/dueDate (shadow-gated)
      7. Record TaskEvent row
      8. Complete job

    ⚠️ Conflict note: to avoid duplicate tasks, set
       TASK_CREATE_ON_COMPLETED_CALL=true (controlled by settings.task_create_on_completed_call).
       The old generic task creation is replaced by this AI-driven version.
    """
    settings = get_settings()
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("create_crm_task: job already claimed | job_id=%s", job_id)
            return

        # ── System pause check ────────────────────────────────────────────────
        from app.core.mode_flags import get_mode_flags
        flags = get_mode_flags(session, settings)
        if flags.system_paused:
            logger.info("create_crm_task: system paused — releasing | job_id=%s", job_id)
            release_job_to_pending(session, job)
            session.commit()
            return

        # ── Outbound campaign pause check ─────────────────────────────────────
        # Resolve campaign_name from the linked CallEvent (not in payload directly).
        if flags.outbound_campaigns_paused:
            _ce_id = (job.payload_json or {}).get("call_event_id", "")
            if _ce_id:
                from app.models.call_event import CallEvent as _CE
                _ce = session.get(_CE, _ce_id)
                _campaign = ((_ce.campaign_name if _ce else None) or "").strip().lower()
                if _campaign in ("new lead", "cold lead"):
                    logger.info(
                        "create_crm_task: outbound campaigns paused — releasing | "
                        "campaign=%r job_id=%s", _campaign, job_id,
                    )
                    release_job_to_pending(session, job, defer_seconds=60)
                    session.commit()
                    return

        # ── Cold Lead-only campaign pause check ───────────────────────────────
        if flags.cold_lead_campaign_paused:
            _ce_id = (job.payload_json or {}).get("call_event_id", "")
            if _ce_id:
                from app.models.call_event import CallEvent as _CE
                _ce = session.get(_CE, _ce_id)
                _campaign = ((_ce.campaign_name if _ce else None) or "").strip().lower()
                if _campaign == "cold lead":
                    logger.info(
                        "create_crm_task: cold lead campaign paused — releasing | "
                        "campaign=%r job_id=%s", _campaign, job_id,
                    )
                    release_job_to_pending(session, job, defer_seconds=60)
                    session.commit()
                    return

        mark_running(session, job)
        payload = job.payload_json or {}
        call_event_id = payload.get("call_event_id", "")
        call_id = payload.get("call_id", "")
        contact_id = payload.get("contact_id", "")
        attempt_count = int(payload.get("attempt_count", 1))

        try:
            logger.info(
                "create_crm_task | job_id=%s call_event_id=%s attempt=%d",
                job_id, call_event_id, attempt_count,
            )

            if not call_event_id:
                raise ValueError(f"Missing call_event_id in job payload | job_id={job_id}")

            from sqlalchemy import select

            from app.models.call_event import CallEvent
            from app.models.lead_state import LeadState
            from app.models.task_event import TaskEvent

            call_event = session.get(CallEvent, call_event_id)
            if call_event is None:
                raise ValueError(f"CallEvent not found | call_event_id={call_event_id}")

            effective_contact_id = contact_id or call_event.contact_id or ""

            # Resolve phone: lead_state → raw_payload_json → empty
            lead = session.scalars(
                select(LeadState).where(LeadState.contact_id == effective_contact_id)
            ).first() if effective_contact_id else None

            contact_phone = (
                (lead.normalized_phone if lead else None)
                or (call_event.raw_payload_json or {}).get("phone_number_to")
                or (call_event.raw_payload_json or {}).get("phone_number")
                or (call_event.raw_payload_json or {}).get("phone")
                or ""
            )

            # call_start_time: Synthflow sends Unix ms in raw_payload_json
            raw = call_event.raw_payload_json or {}
            call_start_time_ms = (
                raw.get("call_start_time")
                or raw.get("startTime")
                or raw.get("start_time")
            )
            try:
                call_start_time_ms = int(call_start_time_ms) if call_start_time_ms else None
            except (TypeError, ValueError):
                call_start_time_ms = None

            # Dedupe: only one successful task per call event
            existing = session.scalars(
                select(TaskEvent).where(
                    TaskEvent.call_event_id == call_event_id,
                    TaskEvent.status == "created",
                )
            ).first()
            if existing:
                logger.info(
                    "create_crm_task: task already exists, skipping | call_event_id=%s",
                    call_event_id,
                )
                complete_job(session, job)
                return

            # ── AI analysis ──────────────────────────────────────────────────
            from app.core.ai_message_generator import generate_ghl_call_analysis

            analysis = generate_ghl_call_analysis(
                transcript=call_event.transcript or "",
                call_start_time_ms=call_start_time_ms,
                duration_seconds=call_event.duration_seconds,
                contact_phone=contact_phone,
                settings=settings,
                session=session,
            )

            logger.info(
                "create_crm_task: analysis done | contact_id=%s classification=%s ai_campaign=%s",
                effective_contact_id, analysis.lead_classification, analysis.ai_campaign,
            )

            # ── Failed-transfer recovery (spec/39) ───────────────────────────────
            # A caller asked for a human, no transfer connected and no callback was booked: a staff task is due NOW even when
            # the AI analysis decided no task was needed (2026-10-23: five requests, no task, lead parked as "human_transfer").
            from app.core import transfer_recovery as _tr

            _ea = (call_event.raw_payload_json or {}).get("executed_actions")
            if _is_shared_voice_call(call_event):
                analysis = _shared_voice_task(session, settings, call_event, analysis, contact_phone)
            elif not analysis.create_task and _tr.needs_callback(call_event.detected_intent, _ea):
                import dataclasses

                from app.core import ai_message_generator as _amg

                _kind = _tr.target_kind(_ea)
                _assignee = {"ipbc": _amg._load_ipbc_ghl_id, "support": _amg._load_support_ghl_id}.get(
                    _kind, _amg._load_admissions_ghl_id)(session, settings)
                _task = _tr.build_task(call_event.lead_name or "", contact_phone, _ea)
                analysis = dataclasses.replace(
                    analysis, create_task=True, task_title=_task["title"], task_description=_task["description"],
                    task_due_date=_task["due_date"], assign_to=_assignee,
                )
                logger.warning(
                    "create_crm_task: human requested, transfer not connected - callback task forced | "
                    "call_event_id=%s kind=%s", call_event_id, _kind,
                )

            # ── Staff call-back follow-up (spec/50): book a reminder / email the staff member. Never blocks the task. ──
            try:
                from app.services import callback_followup as _cbf

                _cbf.process_call(session, settings, call_event, analysis, contact_id=effective_contact_id,
                                  contact_phone=contact_phone)
            except Exception as _cbf_exc:
                logger.error("create_crm_task: callback follow-up failed | call_event_id=%s: %s", call_event_id, _cbf_exc)

            # ── Fetch GHL contact (read — always live, used for field ID resolution) ──
            from app.adapters.ghl import GHLClient

            ghl = GHLClient(settings=settings)
            ghl_contact: dict = {}

            # Detect whether effective_contact_id is a real GHL ID or a phone string.
            # Inbound calls derive contact_id from the caller's phone number; passing
            # that directly to get_contact() returns a 404.  When it looks like a phone
            # we go straight to search_contact_by_phone and use the resolved GHL ID.
            def _looks_like_phone(s: str) -> bool:
                stripped = s.replace(" ", "").replace("-", "").replace("+", "")
                return bool(stripped) and stripped.isdigit()

            if effective_contact_id and not _looks_like_phone(effective_contact_id):
                try:
                    ghl_contact = ghl.get_contact(effective_contact_id)
                    logger.info(
                        "create_crm_task: GHL contact fetched | contact_id=%s name=%r tags=%s",
                        effective_contact_id,
                        ghl_contact.get("contact", {}).get("name", ""),
                        ghl_contact.get("contact", {}).get("tags", []),
                    )
                except Exception as _read_exc:
                    logger.warning(
                        "create_crm_task: GHL contact fetch failed (non-fatal) | "
                        "contact_id=%s: %s",
                        effective_contact_id, _read_exc,
                    )
            else:
                # Phone-derived contact_id or no contact_id — search by phone
                phone_to_search = contact_phone or (
                    effective_contact_id if effective_contact_id else None
                )
                if phone_to_search:
                    try:
                        found = ghl.search_contact_by_phone(phone_to_search)
                        if found:
                            ghl_contact = found
                            resolved_id = found.get("id")
                            if resolved_id:
                                logger.info(
                                    "create_crm_task: GHL contact resolved by phone | "
                                    "phone=%s → contact_id=%s",
                                    phone_to_search, resolved_id,
                                )
                                effective_contact_id = resolved_id
                    except Exception as _read_exc:
                        logger.warning(
                            "create_crm_task: GHL phone search failed (non-fatal) | "
                            "phone=%s: %s",
                            phone_to_search, _read_exc,
                        )

            # ── GHL contact field updates ────────────────────────────────────
            # Build with label keys first, then resolve labels → UUIDs.
            # GHL's PUT /contacts/{id} requires field UUIDs, not label strings.
            label_updates: dict[str, str] = {}
            if settings.ghl_field_mark_as_lead:
                label_updates[settings.ghl_field_mark_as_lead] = (
                    "Yes" if analysis.is_lead_classification else "No"
                )
            if settings.ghl_field_ai_lead_assign_to and analysis.assign_to:
                label_updates[settings.ghl_field_ai_lead_assign_to] = analysis.assign_to
            if settings.ghl_field_support_ticket_3 and analysis.task_description:
                label_updates[settings.ghl_field_support_ticket_3] = analysis.task_description
            if settings.ghl_field_ai_lead_classification and analysis.lead_classification:
                label_updates[settings.ghl_field_ai_lead_classification] = analysis.lead_classification
            if settings.ghl_field_ai_campaign:
                label_updates[settings.ghl_field_ai_campaign] = analysis.ai_campaign

            if label_updates:
                field_updates = _resolve_to_field_ids(ghl, label_updates)
                if field_updates:
                    ghl.update_contact_fields(
                        contact_id=effective_contact_id or "unknown",
                        field_updates=field_updates,
                        mode_flags=flags,
                    )

            # ── GHL task creation ────────────────────────────────────────────
            task_result: dict = {"shadow": True}
            if analysis.create_task:
                task_result = ghl.create_task(
                    contact_id=effective_contact_id or "unknown",
                    title=analysis.task_title,
                    description=analysis.task_description,
                    assigned_to=analysis.assign_to,
                    due_date=analysis.task_due_date,
                    mode_flags=flags,
                )

            provider_task_id = task_result.get("id") if not task_result.get("shadow") else None
            task_event = TaskEvent(
                id=str(uuid.uuid4()),
                call_event_id=call_event_id,
                provider_task_id=provider_task_id,
                status="created",
                created_at=datetime.now(tz=timezone.utc),
            )
            session.add(task_event)
            session.flush()

            # spec/57 C7: email the staff member a shared agent call was transferred to (only once the task is real)
            if analysis.create_task and not task_result.get("shadow") and _is_shared_voice_call(call_event):
                _queue_transfer_notice(session, settings, call_event, effective_contact_id, task_result, analysis,
                                       contact_phone)

            # ── Persist GHL analysis to classification_results for timeline ──
            _persist_ghl_analysis(session, call_event_id, analysis)

            logger.info(
                "create_crm_task: done | call_event_id=%s shadow=%s create_task=%s",
                call_event_id, task_result.get("shadow", False), analysis.create_task,
            )
            complete_job(session, job)

        except Exception as exc:
            logger.exception(
                "create_crm_task: error | job_id=%s call_event_id=%s attempt=%d: %s",
                job_id, call_event_id, attempt_count, exc,
            )
            create_exception(
                session,
                type="crm_task_failed",
                severity="warning",
                context={
                    "call_id": call_id,
                    "call_event_id": call_event_id,
                    "job_id": job_id,
                    "error": str(exc),
                    # propagated to retry job payload so attempt counter carries forward
                    "attempt_count": attempt_count + 1,
                },
                entity_type="call",
                entity_id=call_id or call_event_id,
            )
            fail_job(session, job, reason=str(exc))
            session.commit()
            # In shadow mode cap at 2 total attempts — suppress re-raise so RQ
            # does not queue an additional automatic retry after the limit.
            if not flags.ghl_writes_enabled and attempt_count >= 2:
                logger.warning(
                    "create_crm_task: shadow mode attempt limit reached (%d), not re-raising",
                    attempt_count,
                )
                return
            raise


def _is_shared_voice_call(call_event) -> bool:
    from app.worker.jobs.ai_jobs import _is_shared_voice_call as is_shared

    return is_shared(call_event)


def _queue_transfer_notice(session, settings, call_event, contact_id: str, task_result: dict, analysis,
                           contact_phone: str) -> None:
    """Queue the staff email for a transfer task. Never fails the job: a retry would create the GHL task twice."""
    from app.services import shared_transfer_notice as notice

    # GHL wraps a created task in "task"; without an id the reminder finds it again by its title.
    task_id = str((task_result.get("task") or {}).get("id") or task_result.get("id") or "")
    try:
        with session.begin_nested():
            notice.schedule_first_notice(session, settings, call_event, ghl_contact_id=contact_id, task_id=task_id,
                                         task_title=analysis.task_title, phone=contact_phone)
    except Exception as exc:  # noqa: BLE001 - reported, never allowed to repeat the task
        logger.error("create_crm_task: transfer notice not queued | call_event_id=%s: %s", call_event.id, exc)
        create_exception(session, type="shared_transfer_notice_failed", severity="warning",
                         context={"call_event_id": call_event.id, "error": type(exc).__name__},
                         entity_type="call", entity_id=call_event.id)


def _shared_voice_task(session, settings, call_event, analysis, contact_phone: str):
    """Spec/57 C7: the staff task for a GHL shared voice agent call that tried a transfer, or where a request for a person
    or a booking went nowhere. It replaces the AI-written task (whose text is kept below it) so there is one task per call.
    Returns the analysis unchanged when no person needs to follow up."""
    import dataclasses

    from app.core import ai_message_generator as _amg
    from app.core import callback_followup as _cf
    from app.core import shared_voice_actions as _sva
    from app.core.app_config import get_config_value

    outcome = _sva.outcome_of(call_event.raw_payload_json)
    reason = _sva.followup_reason(call_event.detected_intent, outcome)
    if reason is None:
        return analysis
    try:
        raw_directory = get_config_value("staff_directory", session, settings, None)
    except Exception:  # noqa: BLE001 - the built-in staff list is the fallback
        raw_directory = None
    directory = _cf.parse_directory(raw_directory)
    person = _sva.transfer_staff(outcome["transfers"][-1], directory) if outcome["transfers"] else None
    assignee = (person or {}).get("ghl_id") or analysis.assign_to or _amg._load_admissions_ghl_id(session, settings)
    task = _sva.build_task(reason, outcome, lead_name=call_event.lead_name or "", phone=contact_phone,
                           started=getattr(call_event, "start_time_utc", None) or call_event.created_at,
                           directory=directory)
    description = task["description"]
    if analysis.create_task and analysis.task_description:
        description += f"\n\nFrom the AI reading of the call: {analysis.task_description}"
    logger.warning("create_crm_task: shared voice follow-up task | call_event_id=%s reason=%s", call_event.id, reason)
    return dataclasses.replace(analysis, create_task=True, task_title=task["title"], task_description=description,
                               task_due_date=task["due_date"], assign_to=assignee)


# ── Path 2: GHL update after VM-tier SMS/Email generation ────────────────────

def _mark_outbound_status(session, contact_ids, channel: str, status: str) -> None:
    """Record what really happened to the message Cora generated: 'sent' (handed to GHL) or 'skipped' (not sent -
    opt-out, DND, no-send plan). Only the newest still-'pending' row for this lead and channel from the last day is
    touched, so months-old pending rows are never rewritten. Never raises."""
    from datetime import timedelta

    from sqlalchemy import bindparam, text

    ids = [c for c in dict.fromkeys(contact_ids) if c]
    if not ids:
        return
    try:
        cutoff = datetime.now(tz=timezone.utc) - timedelta(days=1)
        row = session.execute(
            text("""SELECT id FROM outbound_messages
                    WHERE contact_id IN :ids AND channel = :ch AND status = 'pending' AND created_at > :cut
                    ORDER BY created_at DESC LIMIT 1""").bindparams(bindparam("ids", expanding=True)),
            {"ids": ids, "ch": channel, "cut": cutoff}).fetchone()
        if row:
            session.execute(text("UPDATE outbound_messages SET status = :s WHERE id = :i"), {"s": status, "i": row[0]})
    except Exception as exc:                       # bookkeeping must never fail the send
        logger.warning("update_ghl_after_vm_message: could not mark outbound message %s: %s", status, exc)


def update_ghl_after_vm_message(job_id: str) -> None:
    """
    Write GHL contact fields after a VM-tier SMS or Email is generated.

    Path 2 — After VM-tier message generated:
      Fields written (shadow-gated):
        Mark as Lead    → "Yes"
        Support Ticket #2 → generated message body (SMS text or email subject)
        Message         → full generated message body
        Support Ticket #4 → lead classification tag from last analysis
        AI Campaign     → "Yes"

    Payload keys:
      contact_id, channel ('sms'|'email'), message_body, message_subject
    """
    settings = get_settings()
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("update_ghl_after_vm_message: already claimed | job_id=%s", job_id)
            return

        # ── System pause check ────────────────────────────────────────────────
        from app.core.mode_flags import get_mode_flags
        flags = get_mode_flags(session, settings)
        if flags.system_paused:
            logger.info(
                "update_ghl_after_vm_message: system paused — releasing | job_id=%s", job_id
            )
            release_job_to_pending(session, job)
            session.commit()
            return

        # ── Outbound campaign pause check ─────────────────────────────────────
        if flags.outbound_campaigns_paused:
            _campaign = ((job.payload_json or {}).get("campaign_name") or "").strip().lower()
            if _campaign in ("new lead", "cold lead"):
                logger.info(
                    "update_ghl_after_vm_message: outbound campaigns paused — releasing | "
                    "campaign=%r job_id=%s", _campaign, job_id,
                )
                release_job_to_pending(session, job, defer_seconds=60)
                session.commit()
                return

        # ── Cold Lead-only campaign pause check ───────────────────────────────
        if flags.cold_lead_campaign_paused:
            _campaign = ((job.payload_json or {}).get("campaign_name") or "").strip().lower()
            if _campaign == "cold lead":
                logger.info(
                    "update_ghl_after_vm_message: cold lead campaign paused — releasing | "
                    "campaign=%r job_id=%s", _campaign, job_id,
                )
                release_job_to_pending(session, job, defer_seconds=60)
                session.commit()
                return

        mark_running(session, job)
        payload = job.payload_json or {}
        contact_id = payload.get("contact_id", "")
        channel = payload.get("channel", "sms")
        message_body = payload.get("message_body", "")
        message_subject = payload.get("message_subject", "")
        attempt_count = int(payload.get("attempt_count", 1))

        try:
            logger.info(
                "update_ghl_after_vm_message | job_id=%s contact_id=%s channel=%s",
                job_id, contact_id, channel,
            )

            from app.adapters.ghl import GHLClient

            ghl = GHLClient(settings=settings)

            # Detect whether contact_id is a real GHL UUID or a phone string.
            # Payloads from CSV-imported records carry phone numbers, not UUIDs.
            def _looks_like_phone(s: str) -> bool:
                stripped = s.replace(" ", "").replace("-", "").replace("+", "")
                return bool(stripped) and stripped.isdigit()

            # Fetch GHL contact (read — always live) for field ID resolution.
            # If contact_id looks like a phone number, search by phone first.
            ghl_contact: dict = {}
            if contact_id and not _looks_like_phone(contact_id):
                try:
                    ghl_contact = ghl.get_contact(contact_id)
                    logger.info(
                        "update_ghl_after_vm_message: GHL contact fetched | contact_id=%s",
                        contact_id,
                    )
                except Exception as _read_exc:
                    logger.warning(
                        "update_ghl_after_vm_message: GHL contact fetch failed (non-fatal) | "
                        "contact_id=%s: %s",
                        contact_id, _read_exc,
                    )
            elif contact_id:
                # contact_id is a phone number — resolve to real GHL UUID
                try:
                    found = ghl.search_contact_by_phone(contact_id)
                    if found:
                        ghl_contact = found
                        resolved_id = found.get("id")
                        if resolved_id:
                            logger.info(
                                "update_ghl_after_vm_message: GHL contact resolved by phone | "
                                "phone=%s → contact_id=%s",
                                contact_id, resolved_id,
                            )
                            contact_id = resolved_id
                except Exception as _read_exc:
                    logger.warning(
                        "update_ghl_after_vm_message: GHL phone search failed (non-fatal) | "
                        "phone=%s: %s",
                        contact_id, _read_exc,
                    )

            # contact_id must be a real GHL UUID before any write is attempted.
            # If phone resolution above didn't find/couldn't reach a contact,
            # contact_id is still the raw phone string — writing to
            # /contacts/{phone} always 400s. Fail the job explicitly instead
            # of attempting a write that's guaranteed to fail (and would
            # misreport the exception as a GHL field/API problem rather than
            # an unresolved-contact problem).
            if contact_id and _looks_like_phone(contact_id):
                raise RuntimeError(
                    f"Could not resolve GHL contact for phone {contact_id} — "
                    "phone search found no match or failed; skipping write"
                )

            # Which GHL fields to write decides which GHL workflow sends the message
            # (spec/33, app/core/followup_routing.py): email -> Ticket #2 subject + Message
            # body ("AI Agent - Send Email"); sms -> Ticket #4 text ("AI Agent - Send SMS").
            # Ticket #4 is the SMS body, so the lead-classification tag is no longer written there.
            from app.core.app_config import get_str
            from app.core.followup_routing import build_followup_updates

            plan = build_followup_updates(
                settings,
                channel=channel,
                subject=message_subject,
                body=message_body,
                ghl_contact=ghl_contact,
                sms_mode=get_str("sms_delivery_mode", session, settings, "sms"),
                allowed_link_domains=get_str("sms_allowed_link_domains", session, settings, ""),
            )
            label_updates = plan.updates
            summary_only = bool(payload.get("summary_only"))
            if summary_only:
                # A student summary is not a voicemail follow-up: never set Mark as Lead / AI Campaign = Yes or touch the
                # follow-up record. Keep only the field(s) that make GHL send it (spec/48).
                _keep = ({settings.ghl_field_support_ticket_4} if plan.route == "sms"
                         else {settings.ghl_field_support_ticket_2, settings.ghl_field_message})
                for _k in list(label_updates):
                    if _k not in _keep:
                        label_updates.pop(_k)
            if plan.route == "sms_link_to_email":
                logger.info(
                    "update_ghl_after_vm_message: SMS carries a link - delivering by EMAIL instead | "
                    "contact_id=%s job_id=%s", contact_id, job_id,
                )
            if plan.sms_skip_reason:
                logger.info(
                    "update_ghl_after_vm_message: follow-up not delivered (%s) | contact_id=%s job_id=%s",
                    plan.sms_skip_reason, contact_id, job_id,
                )

            # Cora's own opt-out knowledge (do-not-contact flags, STOP replies, opt-outs awaiting review) must stop
            # the send even when GHL's DND is not (yet) set. Only the send-trigger fields are removed (spec/36).
            if plan.route != "sms" or (settings.ghl_field_support_ticket_4 in label_updates):
                from app.services import optout as _optout

                _eff = "sms" if plan.route == "sms" else "email"
                _why = _optout.cora_block_reason(session, [contact_id, payload.get("contact_id", "")], _eff)
                if _why:
                    _triggers = (
                        {settings.ghl_field_support_ticket_4} if _eff == "sms"
                        else {settings.ghl_field_support_ticket_2, settings.ghl_field_message}
                    )
                    for _f in _triggers:
                        label_updates.pop(_f, None)
                    logger.warning(
                        "update_ghl_after_vm_message: %s withheld - %s | contact_id=%s job_id=%s",
                        _eff, _why, contact_id, job_id)
                    plan = plan.__class__(plan.updates, f"withheld: {_why}", plan.route)

            # ── Pre-send SMS gate (spec/34): writing Ticket #4 SENDS the text, so every SMS is
            # checked first - TCPA hours, content rules, Pacific-day budget (max 999 segments),
            # provider pacing. A text that does not fit today moves to the next legal send time.
            _handed_off = False
            sms_ledger_id: str | None = None
            sms_field = settings.ghl_field_support_ticket_4
            if plan.route == "sms" and not plan.sms_skip_reason and sms_field and sms_field in label_updates:
                from datetime import datetime as _dt
                from datetime import timezone as _tz

                from app.core import sms_gate
                from app.core.campaign_schedule import get_contact_timezone
                from app.services import sms_ledger

                _now = _dt.now(tz=_tz.utc)
                _tz_name = get_contact_timezone(session, contact_id, settings)
                _legal = sms_gate.next_legal_send_time(_now, _tz_name)
                _until = _legal if _legal > _now else None
                if _until is None and flags.ghl_writes_enabled:
                    res = sms_ledger.reserve(settings, contact_id=contact_id, body=label_updates[sms_field],
                                             source="followup", tz_name=_tz_name, now=_now)
                    if res.allowed:
                        sms_ledger_id = res.ledger_id
                    elif res.defer_until is not None:
                        _until = res.defer_until
                    else:                               # content rule broken -> never texted
                        label_updates.pop(sms_field, None)
                        logger.warning(
                            "update_ghl_after_vm_message: SMS blocked by gate (%s) | contact_id=%s job_id=%s",
                            res.reason, contact_id, job_id)
                if _until is not None:
                    logger.info(
                        "update_ghl_after_vm_message: SMS deferred to %s (%s) | contact_id=%s job_id=%s",
                        _until.isoformat(), "outside TCPA hours or budget/pacing", contact_id, job_id)
                    release_job_to_pending(
                        session, job, defer_seconds=max(int((_until - _now).total_seconds()), 1))
                    session.commit()
                    return

            field_updates = _resolve_to_field_ids(ghl, label_updates) if label_updates else {}
            if field_updates:
                try:
                    write_result = ghl.update_contact_fields(
                        contact_id=contact_id or "unknown",
                        field_updates=field_updates,
                        mode_flags=flags,
                    )
                except Exception:
                    if sms_ledger_id:
                        sms_ledger.mark_failed(sms_ledger_id, "GHL write failed")
                    raise
                if sms_ledger_id:
                    if write_result.get("shadow"):
                        sms_ledger.mark_failed(sms_ledger_id, "shadow mode - not sent")
                    else:
                        sms_ledger.mark_sent(sms_ledger_id)
                # Delivery health (spec/35): remember what we asked GHL to send, so the monitor can
                # tell "handed over" from "arrived". Email route = Ticket #2 write; SMS = Ticket #4 write.
                if not write_result.get("shadow") and not plan.sms_skip_reason:
                    from app.services.channel_health import record_handoff

                    sent_channel = (
                        "sms" if (plan.route == "sms" and sms_field in label_updates)
                        else "email" if plan.route != "sms" else None
                    )
                    if sent_channel:
                        record_handoff(session, sent_channel, contact_id, "crm_job")
                        _handed_off = True
                # Shadow mode: log what would have been written to GHL so
                # operators can inspect the exact fields via Lead Journey.
                if write_result.get("shadow"):
                    from app.worker.shadow import log_shadow_action
                    # Build human-readable field map (label → value)
                    label_map: dict[str, str] = {}
                    if settings.ghl_field_mark_as_lead and settings.ghl_field_mark_as_lead in field_updates:
                        label_map["Mark as Lead"] = field_updates[settings.ghl_field_mark_as_lead]
                    if settings.ghl_field_support_ticket_2 and settings.ghl_field_support_ticket_2 in field_updates:
                        label_map["Support Ticket #2"] = field_updates[settings.ghl_field_support_ticket_2]
                    if settings.ghl_field_message and settings.ghl_field_message in field_updates:
                        label_map["Message"] = field_updates[settings.ghl_field_message]
                    if settings.ghl_field_ai_campaign and settings.ghl_field_ai_campaign in field_updates:
                        label_map["AI Campaign"] = field_updates[settings.ghl_field_ai_campaign]
                    if settings.ghl_field_support_ticket_4 and settings.ghl_field_support_ticket_4 in field_updates:
                        label_map["Support Ticket #4"] = field_updates[settings.ghl_field_support_ticket_4]
                    log_shadow_action(
                        session,
                        contact_id=contact_id or "unknown",
                        action_type="ghl_contact_update",
                        payload={
                            "operation": "update_ghl_after_vm_message",
                            "channel": channel,
                            "fields": label_map,
                        },
                    )

            if flags.ghl_writes_enabled and not summary_only:
                _mark_outbound_status(session, [payload.get("contact_id", ""), contact_id], channel,
                                      "sent" if _handed_off else "skipped")
                if not _handed_off:
                    logger.warning(
                        "update_ghl_after_vm_message: %s NOT sent (withheld, opted out or no-send plan) | contact_id=%s job_id=%s",
                        channel, contact_id, job_id)
            logger.info(
                "update_ghl_after_vm_message: done | contact_id=%s fields=%s",
                contact_id, list(field_updates.keys()),
            )
            complete_job(session, job)

        except Exception as exc:
            logger.exception(
                "update_ghl_after_vm_message: error | job_id=%s contact_id=%s attempt=%d: %s",
                job_id, contact_id, attempt_count, exc,
            )
            create_exception(
                session,
                type="ghl_vm_message_update_failed",
                severity="warning",
                context={
                    "contact_id": contact_id,
                    "job_id": job_id,
                    "error": str(exc),
                    "attempt_count": attempt_count + 1,
                    # Retry-Now/Retry-Delay re-enqueue this job using this
                    # context as the new payload — these fields aren't
                    # re-derivable from anywhere else (the VM follow-up text
                    # only ever exists in the original job's payload), so
                    # without them a retry silently writes blank Message/
                    # Support Ticket #2 fields to the lead's GHL contact
                    # instead of resending the real content. Regression:
                    # job_id=b0254520-bda6-48b7-ace2-4c753b5c8bd6 (2026-09-17).
                    "channel": channel,
                    "message_body": message_body,
                    "message_subject": message_subject,
                    "campaign_name": payload.get("campaign_name", ""),
                    # a retried student-summary hand-off must stay a summary: no Mark as Lead / AI Campaign writes (spec/48)
                    "summary_only": bool(payload.get("summary_only")),
                    "summary_call_event_id": payload.get("summary_call_event_id", ""),
                },
                entity_type="lead",
                entity_id=contact_id,
            )
            fail_job(session, job, reason=str(exc))
            session.commit()
            # In shadow mode cap at 2 total attempts — suppress re-raise so RQ
            # does not queue an additional automatic retry after the limit.
            if not flags.ghl_writes_enabled and attempt_count >= 2:
                logger.warning(
                    "update_ghl_after_vm_message: shadow mode attempt limit reached (%d), not re-raising",
                    attempt_count,
                )
                return
            raise


def _persist_ghl_analysis(session, call_event_id: str, analysis) -> None:
    """
    Store the GHL call analysis result into classification_results so that
    lead_classification and call_detailed_summary appear in the timeline.

    Uses prompt_family='ghl_call_analysis' to distinguish from the old
    lead_stage_classifier row that run_call_analysis inserts.
    No unique constraint on call_event_id — both rows coexist safely.
    """
    if not call_event_id:
        return
    try:
        from app.models.classification import ClassificationResult

        record = ClassificationResult(
            id=str(uuid.uuid4()),
            call_event_id=call_event_id,
            model_used="gpt-4o-mini",
            prompt_family="ghl_call_analysis",
            prompt_version="v1",
            output_json={
                "lead_classification":   analysis.lead_classification,
                "is_lead":               analysis.is_lead_classification,
                "ai_campaign":           analysis.ai_campaign,
                "call_detailed_summary": analysis.call_detailed_summary,
                "task_title":            analysis.task_title,
                "assign_to":             analysis.assign_to,
                "call_start_time":       analysis.call_start_time_formatted,
                "task_due_date":         analysis.task_due_date,
            },
            created_at=datetime.now(tz=timezone.utc),
        )
        session.add(record)
        session.flush()
    except Exception as exc:
        logger.error(
            "_persist_ghl_analysis: failed (non-fatal) | call_event_id=%s: %s",
            call_event_id, exc,
        )


def _get_latest_classification(session, contact_id: str) -> str | None:
    """
    Return the most recent lead_classification tag from classification_results
    for this contact, or None if not found.
    """
    try:
        from sqlalchemy import select

        from app.models.call_event import CallEvent
        from app.models.classification import ClassificationResult

        # Find the most recent call_event for this contact
        call_event = session.scalars(
            select(CallEvent)
            .where(CallEvent.contact_id == contact_id)
            .order_by(CallEvent.created_at.desc())
            .limit(1)
        ).first()
        if not call_event:
            return None

        cr = session.scalars(
            select(ClassificationResult)
            .where(ClassificationResult.call_event_id == call_event.id)
            .order_by(ClassificationResult.created_at.desc())
            .limit(1)
        ).first()
        if not cr or not cr.output_json:
            return None

        return (cr.output_json or {}).get("lead_classification") or None

    except Exception:
        return None


# ── Feature 3: Student Recap Delivery ────────────────────────────────────────

def send_student_summary(job_id: str) -> None:
    """
    Deliver the student recap to GHL when consent is YES.

    1. Claim the job
    2. Load SummaryResult by call_event_id
    3. Consent gate: summary_consent must equal 'YES' — any other value exits cleanly
    4. Write summary to GHL contact field (shadow-gated)
    5. Record audit log entry
    6. Complete job
    """
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("send_student_summary: job already claimed | job_id=%s", job_id)
            return

        mark_running(session, job)
        payload = job.payload_json or {}
        call_event_id = payload.get("call_event_id", "")
        call_id = payload.get("call_id", "")

        try:
            logger.info(
                "send_student_summary | job_id=%s call_event_id=%s", job_id, call_event_id
            )

            if not call_event_id:
                raise ValueError(f"Missing call_event_id in job payload | job_id={job_id}")

            from sqlalchemy import select

            from app.models.call_event import CallEvent
            from app.models.summary import SummaryResult

            summary = session.scalars(
                select(SummaryResult).where(
                    SummaryResult.call_event_id == call_event_id
                )
            ).first()

            if summary is None:
                logger.info(
                    "send_student_summary: no summary found, skipping | call_event_id=%s",
                    call_event_id,
                )
                complete_job(session, job)
                return

            if summary.summary_consent != "YES":
                logger.info(
                    "send_student_summary: consent=%r (not YES), skipping | call_event_id=%s",
                    summary.summary_consent, call_event_id,
                )
                complete_job(session, job)
                return

            if not summary.student_summary:
                logger.info(
                    "send_student_summary: empty summary text, skipping | call_event_id=%s",
                    call_event_id,
                )
                complete_job(session, job)
                return

            call_event = session.get(CallEvent, call_event_id)
            contact_id = call_event.contact_id if call_event else None

            if not contact_id:
                raise RuntimeError("student summary NOT sent: the call has no GHL contact id")

            # The text goes through the same pipeline as every other Cora SMS (spec/33, spec/34, spec/48): a job that writes
            # Support Issue Ticket #4 (the body of GHL's "AI Agent - Send SMS" workflow) after the do-not-disturb / opt-out /
            # texting-hours / daily-budget checks; a summary with a non-allow-listed link goes by email instead. One hand-off
            # per call: a retry of this job must not text the caller twice.
            from app.models import ScheduledJob
            from app.worker.scheduler import schedule_job

            already = session.scalars(
                select(ScheduledJob).where(
                    ScheduledJob.job_type == "update_ghl_after_vm_message",
                    ScheduledJob.entity_id == contact_id,
                    ScheduledJob.payload_json["summary_call_event_id"].as_string() == call_event_id,
                )
            ).first()
            if already is None:
                schedule_job(
                    session=session,
                    job_type="update_ghl_after_vm_message",
                    entity_type="lead",
                    entity_id=contact_id,
                    run_at=datetime.now(tz=timezone.utc),
                    payload={
                        "contact_id": contact_id,
                        "channel": "sms",
                        "message_body": summary.student_summary,
                        "message_subject": "Your call summary from Colaberry",
                        "campaign_name": "",
                        "summary_only": True,
                        "summary_call_event_id": call_event_id,
                    },
                    rq_queue=None,
                    rq_job_func=update_ghl_after_vm_message,
                )
            logger.info("send_student_summary: handed to the SMS pipeline | call_event_id=%s duplicate=%s",
                        call_event_id, already is not None)

            _record_summary_audit(session, call_event_id, call_id, contact_id)
            complete_job(session, job)

        except Exception as exc:
            logger.exception(
                "send_student_summary: error | job_id=%s call_event_id=%s: %s",
                job_id, call_event_id, exc,
            )
            create_exception(
                session,
                type="student_summary_delivery_failed",
                severity="warning",
                context={
                    "call_id": call_id,
                    "call_event_id": call_event_id,
                    "job_id": job_id,
                    "error": str(exc),
                },
                entity_type="call",
                entity_id=call_id or call_event_id,
            )
            fail_job(session, job, reason=str(exc))
            session.commit()
            raise


def _record_summary_audit(
    session, call_event_id: str, call_id: str, contact_id: str | None
) -> None:
    """Append an audit log entry for the student summary delivery."""
    from app.models.audit import AuditLog

    record = AuditLog(
        id=str(uuid.uuid4()),
        entity_type="call",
        entity_id=call_id or call_event_id,
        action="student_summary_delivered",
        operator_id="system",
        context_json={
            "call_event_id": call_event_id,
            "contact_id": contact_id or "",
        },
        created_at=datetime.now(tz=timezone.utc),
    )
    session.add(record)
    session.flush()
