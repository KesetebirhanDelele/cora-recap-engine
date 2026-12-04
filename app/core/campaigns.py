"""
Campaign entry — places a lead into a named outreach campaign.

enter_campaign() is the single public entry point.  It:
  1. Cancels all pending/claimed jobs for the lead (clean slate).
  2. Resets the voicemail tier counter to None (fresh progression).
  3. Updates campaign_name so tier_policy picks up the right delay schedule.
  4. Schedules a launch_outbound_call job to make the first call.

Supported campaign types
------------------------
  "cold_lead"  — Cold Lead voicemail tier campaign.
                 Sets campaign_name = "Cold Lead" (matches tier_policy key).
                 Uses cold_vm_tier_* delay settings.
  "new_lead"   — New Lead voicemail tier campaign (initial inbound).
                 Sets campaign_name = "New Lead" (matches tier_policy key).
                 Uses new_vm_tier_* delay settings.
Idempotency
-----------
  If a pending launch_outbound_call already exists for this contact after
  cancellation, a duplicate is not created.  (Cancellation itself should
  remove any prior pending calls, so this is a belt-and-suspenders guard.)

Lead name
---------
  LeadState does not store the contact's display name — it is only present in
  call event payloads.  Campaign-entry calls will use an empty lead_name,
  which causes Synthflow to default to "Customer".

Call spacing
------------
  The first-touch job's run_at is slot-aware (see spec/21) — it is placed on
  the same shared 75-second bucket grid voicemail-tier retries already use
  (voicemail_jobs.py::_slot_aware_run_at), not scheduled at a bare `now`.
  This closes a gap where multiple leads entering a campaign close together
  (e.g. nurture_scheduler.py's up-to-50-lead batch) could previously produce
  several launch_outbound_call jobs with near-identical run_at and no
  collision protection between them.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Maps campaign_type slug → canonical campaign_name stored in lead_state.campaign_name
# and passed to tier_policy.get_tier_policy().
_CAMPAIGN_NAMES: dict[str, str] = {
    "cold_lead": "Cold Lead",
    "new_lead":  "New Lead",
}

# Campaign switch rules: (current_campaign_name_lower, intent) → new_campaign_name
#
# New Lead → Cold Lead: lead is cooling off (not ready, uncertain)
# Cold Lead → New Lead: lead expresses genuine interest (re_engaged only)
#
# Callback/call-later intents are intentionally excluded — they signal the lead
# wants to engage at a better time, not a change in engagement level.
#
# Guard: these switches are only applied to leads that are NOT currently in an
# active voicemail tier sequence.  A lead mid-sequence (ai_campaign_value not
# None and not terminal "3") maintains its campaign_name until the sequence
# ends.  The guard is enforced in ai_jobs.py before calling apply_campaign_switch.
_SWITCH_RULES: dict[tuple[str, str], str] = {
    ("new lead", "interested_not_now"): "Cold Lead",
    ("new lead", "uncertain"):          "Cold Lead",
    ("cold lead", "re_engaged"):        "New Lead",
}


def _record_skip(session: Session, lead: Any, campaign_name: str, reason: str, detail: str = "") -> None:
    """Durable record of why a lead was NOT entered into a campaign (the INFO log line is not kept on the server, so a
    trigger that "did nothing" used to leave no trace). Never raises."""
    try:
        import uuid
        from datetime import datetime, timezone

        from app.models.audit import AuditLog

        session.add(AuditLog(
            id=str(uuid.uuid4()), entity_type="campaign_entry", entity_id=str(lead.contact_id),
            action="campaign_entry_skipped", operator_id="system",
            context_json={"campaign": campaign_name, "reason": reason, "detail": detail[:200]},
            created_at=datetime.now(tz=timezone.utc)))
        session.flush()
    except Exception as exc:
        logger.warning("enter_campaign: could not record skip (%s): %s", reason, exc)


def enter_campaign(
    session: Session,
    lead: Any,
    campaign_type: str,
    settings: Any = None,
) -> None:
    """
    Place a lead into the named campaign.

    Idempotent: safe to call multiple times for the same lead — duplicate
    outbound calls are suppressed by the pending-job check.
    """
    from sqlalchemy import update

    from app.models.lead_state import LeadState
    from app.worker.jobs.voicemail_jobs import _slot_aware_run_at
    from app.worker.scheduler import schedule_job

    campaign_name = _CAMPAIGN_NAMES.get(campaign_type)
    if campaign_name is None:
        logger.error(
            "enter_campaign: unknown campaign_type=%r | contact_id=%s",
            campaign_type, lead.contact_id,
        )
        return

    # ── Outbound campaign pause check ───────────────────────────────────────
    # Centralized here (not duplicated per-caller) so every current and future
    # entry point into cold_lead/new_lead is protected uniformly — this is the
    # same check nurture_scheduler.py applies before calling enter_campaign();
    # intent_actions.py's direct calls previously bypassed it entirely.
    if settings is not None:
        from app.core.mode_flags import get_mode_flags
        flags = get_mode_flags(session, settings)
        if flags.outbound_campaigns_paused:
            logger.info(
                "enter_campaign: outbound campaigns paused — skipping entry | "
                "contact_id=%s campaign=%s", lead.contact_id, campaign_name,
            )
            _record_skip(session, lead, campaign_name, "outbound_campaigns_paused")
            return
        if campaign_type == "cold_lead" and flags.cold_lead_campaign_paused:
            logger.info(
                "enter_campaign: cold lead campaign paused — skipping entry | "
                "contact_id=%s campaign=%s", lead.contact_id, campaign_name,
            )
            _record_skip(session, lead, campaign_name, "cold_lead_campaign_paused")
            return
        # New Lead switched Off on the dashboard (Kes, 2026-12-04): book nothing. Holding calls instead jammed the
        # call spreader and stalled Cold Lead calling. Switching New Lead back on books calls for new arrivals only.
        from app.core import new_lead_dialer as _nld
        if campaign_type == "new_lead" and getattr(flags, "new_lead_dialer", _nld.DEFAULT_DIALER) == _nld.OFF:
            logger.info(
                "enter_campaign: New Lead is off — skipping entry | contact_id=%s campaign=%s",
                lead.contact_id, campaign_name,
            )
            _record_skip(session, lead, campaign_name, "new_lead_off")
            return

    # ── Do-not-call guard ────────────────────────────────────────────────────
    # lead_state.do_not_call is set by handle_intent() from live-call
    # detection but was never checked before dialing — a previously-known,
    # separately-tracked gap (see PROGRESS.md, 2026-07-15 session) closed here.
    # Logged, not raised as an exception: GHL re-enrolls already-worked /
    # do_not_call contacts routinely (its Cold Lead list has no way to know
    # Cora flagged them), so a suppression here is expected list churn, not an
    # anomaly worth a dashboard alert. See PROGRESS.md 2026-09-09.
    if getattr(lead, "do_not_call", False):
        logger.info(
            "enter_campaign: do_not_call set — skipping entry | contact_id=%s campaign=%s",
            lead.contact_id, campaign_name,
        )
        _record_skip(session, lead, campaign_name, "do_not_call")
        return

    # ── "Not interested" cool-off / wrong number (spec/36) ───────────────────
    # GHL re-sends closed leads; without this a person who said no was simply
    # scheduled again (found live 2026-12-04). Database only; fails open.
    from app.services import stop_memory
    hold = stop_memory.contact_hold(session, settings, lead.contact_id, lead.normalized_phone)
    if hold is not None:
        logger.info(
            "enter_campaign: %s — skipping entry | contact_id=%s campaign=%s",
            hold.reason, lead.contact_id, campaign_name,
        )
        _record_skip(session, lead, campaign_name, hold.skip_reason)
        return

    # ── Urgent-escalation guard ──────────────────────────────────────────────
    # A lead who recently escalated to a human or had a callback/appointment
    # booked must not be re-entered into an unrelated cold-pitch campaign
    # until a sales rep has triaged it. See app.core.escalation_guard.
    from app.core.escalation_guard import check_urgent_unresolved
    escalation = check_urgent_unresolved(session, lead.contact_id)
    if escalation is not None:
        # Logged, not raised as an exception — expected suppression an
        # operator can't action, not a dashboard alert. The log line is the
        # audit trail. See launch_outbound_call_job()'s matching guard.
        logger.warning(
            "enter_campaign: urgent unresolved escalation — skipping entry | "
            "contact_id=%s campaign=%s detected_intent=%s call_time=%s",
            lead.contact_id, campaign_name,
            escalation["detected_intent"], escalation["call_time"],
        )
        _record_skip(session, lead, campaign_name, "urgent_escalation_unresolved", str(escalation.get("detected_intent")))
        return

    # ── Enrolled-student guard (spec/27) ─────────────────────────────────────
    # GHL keeps enrolling current students into the cold-pitch campaign via a
    # stale `AI Campaign` field that is never cleared on enrollment. Students
    # must not be cold-called. The durable fix is GHL-side (tracked with Ali);
    # this is the Cora backstop. Reads GHL live (LeadState has no student
    # concept) — needs settings to build a GHLClient, so skip when absent, the
    # same graceful degradation the pause-flag check above uses. Fails open.
    #
    # Logged with its reason, NOT raised as an exception: until the GHL-side
    # fix lands, GHL re-enrolls every current student into this campaign on
    # each workflow re-evaluation, so a suppression here is expected list
    # churn — nothing for an operator to action, so no dashboard exception /
    # alert. Same treatment as the do_not_call guard above (see PROGRESS.md
    # 2026-09-09). The server log is the audit trail for pushing the GHL fix.
    if settings is not None:
        from app.core.student_guard import check_is_student
        student = check_is_student(
            lead.normalized_phone or lead.contact_id, settings
        )
        if student is not None:
            logger.info(
                "enter_campaign: contact is a student — skipping entry | "
                "contact_id=%s campaign=%s reason=%s matched_tags=%s",
                lead.contact_id, campaign_name,
                student["classification_source"], student["matched_tags"],
            )
            _record_skip(session, lead, campaign_name, "enrolled_student", ",".join(student["matched_tags"] or []))
            return

    # ── Attempt cap (spec/54) ────────────────────────────────────────────────
    # A person who has reached the lifetime attempt cap is not re-entered (this is what stops the 45-day cold-lead
    # re-sends). Database only; fails open. launch_outbound_call_job() checks again at dial time.
    if settings is not None:
        from app.core.attempt_cap import check_attempt_cap
        capped = check_attempt_cap(session, lead.normalized_phone or lead.contact_id, settings)
        if capped is not None:
            logger.info(
                "enter_campaign: attempt cap reached — skipping entry | contact_id=%s campaign=%s "
                "lifetime=%s since_era=%s cap=%s",
                lead.contact_id, campaign_name, capped["lifetime"], capped["since_era"], capped["cap"],
            )
            _record_skip(session, lead, campaign_name, "attempt_cap_reached",
                         f"lifetime={capped['lifetime']},since_era={capped['since_era']}")
            return

    # ── Explorer guard (spec/51) ─────────────────────────────────────────────
    # Explorer sign-ups are worked by Rose and Taiwo, never by Cora's AI campaigns. Same shape and
    # fail-open behaviour as the student guard above. The tag can land a moment after GHL sends the webhook,
    # so launch_outbound_call_job() checks again at dial time.
    if settings is not None:
        from app.core.explorer_guard import check_is_explorer
        explorer = check_is_explorer(lead.normalized_phone or lead.contact_id, settings)
        if explorer is not None:
            logger.info(
                "enter_campaign: contact is an Explorer sign-up — skipping entry | "
                "contact_id=%s campaign=%s matched_tags=%s",
                lead.contact_id, campaign_name, explorer["matched_tags"],
            )
            _record_skip(session, lead, campaign_name, "explorer_excluded", ",".join(explorer["matched_tags"] or []))
            return

    # 1. Cancel existing pending jobs (clean slate for the new campaign)
    cancelled = _cancel_pending_jobs(session, lead.contact_id)
    if cancelled:
        logger.info(
            "enter_campaign: cancelled %d pending job(s) | contact_id=%s campaign=%s",
            cancelled, lead.contact_id, campaign_type,
        )

    # 2 + 3. Reset voicemail tier, set campaign name, and clear any stale
    # nurture-wait timestamp (see intent_actions.py / nurture_scheduler.py —
    # next_action_at is a one-shot "come back to this lead at this time"
    # marker; once a campaign entry has fired, whether from nurture graduating
    # or a fresh GHL trigger, its job is done. Left uncleared, it lingers
    # indefinitely and can outrank a genuinely-scheduled call in the
    # dashboard's Scheduled Actions view (LEAST(scheduled_job.run_at,
    # next_action_at) picks the older stale value), hiding real upcoming
    # calls from view — see PROGRESS.md 2026-08-24 for the incident this
    # was found from.
    now = datetime.now(tz=timezone.utc)
    # A lead closed for "not interested" whose cool-off has passed is reopened, or its follow-ups would stay blocked.
    reopen = {}
    if (getattr(lead, "status", None) == "closed"
            and stop_memory.cooled_off(session, settings, lead.contact_id, lead.normalized_phone)):
        reopen = {"status": "active"}
    session.execute(
        update(LeadState)
        .where(LeadState.id == lead.id, LeadState.version == lead.version)
        .values(
            **reopen,
            ai_campaign_value=None,
            campaign_name=campaign_name,
            next_action_at=None,
            version=lead.version + 1,
            updated_at=now,
        )
    )
    session.flush()
    session.refresh(lead)

    # 4. Schedule first outbound call (idempotent)
    # A phone-shaped contact_id is the one field in this data model with a
    # guaranteed dialable-number invariant (see call_intake.py's
    # phone-derived-contact_id convention), so it wins. normalized_phone can be
    # missing or, historically, corrupted by an inbound-call fallback bug
    # (spec/24) that wrote Cora's own agent line into it - that made a lead
    # dial the agent number (caught by the blocked-number guard, 2026-10-02).
    # It is only used when contact_id is not a phone number (e.g. a GHL id).
    cid_phone = lead.contact_id if lead.contact_id and lead.contact_id.startswith("+") else ""
    phone = cid_phone or lead.normalized_phone or ""
    if cid_phone and lead.normalized_phone and lead.normalized_phone != cid_phone:
        logger.warning(
            "enter_campaign: normalized_phone differs from phone-shaped contact_id - dialing contact_id | "
            "contact_id=%s normalized_phone=%s",
            lead.contact_id, lead.normalized_phone,
        )
    if not phone:
        logger.warning(
            "enter_campaign: no phone number — outbound call not scheduled | "
            "contact_id=%s campaign=%s",
            lead.contact_id, campaign_type,
        )
        _record_skip(session, lead, campaign_name, "no_phone_number")
        return

    if _has_pending_outbound(session, lead.contact_id):
        logger.info(
            "enter_campaign: pending outbound already exists, skipping | "
            "contact_id=%s campaign=%s",
            lead.contact_id, campaign_type,
        )
        return

    schedule_job(
        session=session,
        job_type="launch_outbound_call",
        entity_type="lead",
        entity_id=lead.contact_id,
        run_at=_slot_aware_run_at(session, 0, campaign_name),
        payload={
            "contact_id": lead.contact_id,
            "phone_number": phone,
            "lead_name": "",         # not stored on lead_state; Synthflow defaults to "Customer"
            "campaign_name": campaign_name,
            "source": f"campaign_entry:{campaign_type}",
        },
    )
    logger.info(
        "enter_campaign: first outbound scheduled | contact_id=%s campaign=%s",
        lead.contact_id, campaign_type,
    )


# ---------------------------------------------------------------------------
# Campaign switching
# ---------------------------------------------------------------------------

def evaluate_campaign_switch(campaign_name: str, intent: str) -> str | None:
    """
    Return the new campaign name if the intent warrants a switch, else None.

    Pure function — no DB access.  Callers decide whether to apply the result.

    Rules:
      New Lead + interested_not_now → Cold Lead  (lead cooling off)
      New Lead + uncertain          → Cold Lead  (lead cooling off)
      Cold Lead + re_engaged        → New Lead   (lead expressing genuine interest)
    """
    key = ((campaign_name or "").strip().lower(), intent)
    return _SWITCH_RULES.get(key)


def apply_campaign_switch(
    session: Session,
    lead: Any,
    new_campaign_name: str,
    *,
    reason: str,
) -> None:
    """
    Update campaign_name in place — lightweight field update only.

    Does NOT reset the voicemail tier, cancel jobs, or schedule new calls.
    The tier continues from its current position using the new campaign's
    delay policy on the next voicemail job.

    Uses optimistic concurrency (version increment).
    Writes one audit_log row on success so Lead Journey can show campaign history.
    """
    import uuid

    from sqlalchemy import update

    from app.models.audit import AuditLog
    from app.models.lead_state import LeadState

    old_campaign = lead.campaign_name
    now = datetime.now(tz=timezone.utc)

    result = session.execute(
        update(LeadState)
        .where(LeadState.id == lead.id, LeadState.version == lead.version)
        .values(
            campaign_name=new_campaign_name,
            version=lead.version + 1,
            updated_at=now,
        )
    )
    session.flush()

    if result.rowcount == 0:
        logger.warning(
            "apply_campaign_switch: version conflict, switch not applied | "
            "contact_id=%s reason=%s",
            lead.contact_id, reason,
        )
        return

    logger.info(
        "CAMPAIGN SWITCH: %r → %r | contact_id=%s reason=%s",
        old_campaign, new_campaign_name, lead.contact_id, reason,
    )

    session.add(AuditLog(
        id=str(uuid.uuid4()),
        entity_type="lead",
        entity_id=lead.contact_id,
        action="campaign_switch",
        operator_id="system",
        context_json={"from": old_campaign, "to": new_campaign_name, "reason": reason},
        created_at=now,
    ))
    session.flush()

    # Publish dashboard event (non-fatal)
    try:
        from app.services.event_publisher import publish_event
        publish_event(
            session=session,
            event_type="campaign_switched",
            entity_type="lead",
            entity_id=lead.contact_id,
            contact_id=lead.contact_id,
            message=f"Campaign switch: {old_campaign!r} → {new_campaign_name!r}",
            payload={"from": old_campaign, "to": new_campaign_name, "reason": reason},
        )
    except Exception as _pub_exc:
        logger.debug("apply_campaign_switch: event publish skipped: %s", _pub_exc)


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _cancel_pending_jobs(session: Session, contact_id: str) -> int:
    """Cancel all pending/claimed/running jobs whose payload references this contact."""
    from sqlalchemy import update

    from app.models.scheduled_job import ScheduledJob

    now = datetime.now(tz=timezone.utc)
    result = session.execute(
        update(ScheduledJob)
        .where(
            ScheduledJob.payload_json["contact_id"].as_string() == contact_id,
            ScheduledJob.status.in_(["pending", "claimed", "running"]),
        )
        .values(status="cancelled", updated_at=now)
    )
    session.flush()
    return result.rowcount


def _has_pending_outbound(session: Session, contact_id: str) -> bool:
    """Return True if a pending launch_outbound_call already exists for this contact."""
    from sqlalchemy import select

    from app.models.scheduled_job import ScheduledJob

    existing = session.scalars(
        select(ScheduledJob).where(
            ScheduledJob.payload_json["contact_id"].as_string() == contact_id,
            ScheduledJob.job_type == "launch_outbound_call",
            ScheduledJob.status.in_(["pending", "claimed", "running"]),
        )
    ).first()
    return existing is not None
