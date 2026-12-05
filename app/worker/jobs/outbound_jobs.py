"""
Outbound call launch job — runs on the `default` RQ queue.

Executes the Synthflow Make Call workflow for a scheduled outbound call.
This job is enqueued by POST /v1/test/calls/outbound and by the production
outbound call scheduler.

Job lifecycle:
  1. Claim the ScheduledJob row
  2. Read phone, lead_name, campaign_name from payload
  3. Check campaign active window in caller's local timezone (live mode only).
     If outside window: cancel current job, reschedule at next window-open time.
  4. Call SynthflowClient.launch_new_lead_call()
  5. Log the result and complete the job
  6. On failure: create exception record, fail the job

The Synthflow call completion arrives separately via:
  POST /v1/webhooks/calls (completed-call webhook)
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db import get_sync_session
from app.worker.claim import claim_job, complete_job, fail_job, get_worker_id, mark_running, release_job_to_pending
from app.worker.exceptions import create_exception

logger = logging.getLogger(__name__)

_CALL_BATCH_SIZE = 4     # calls per slot
_CALL_SLOT_SECONDS = 300  # 5-minute slot window
# Spacing between individual calls within a slot: 300 / 4 = 75 s.
# Calls in the same batch fire at +0s, +75s, +150s, +225s — never simultaneously.
_CALL_WITHIN_SLOT_SPACING = _CALL_SLOT_SECONDS // _CALL_BATCH_SIZE  # 75 s

# Fixed global anchor for bucket alignment — shared with voicemail_jobs.py's
# retry scheduling so every launch_outbound_call job (fresh calls, deferred
# calls, voicemail-tier retries, and lead-requested exact-time callbacks)
# lands on the same grid and can be checked for collisions against each
# other, regardless of which code path scheduled it.
_EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc)
# Postgres advisory-lock key that serializes launch_outbound_call bucket
# allocation across concurrent schedulers (spec/29). Arbitrary fixed constant.
_BUCKET_ALLOC_LOCK_KEY = 2909_0001
# Bound the free-bucket search to the same 4-hour horizon the old count-based
# version used, so behavior doesn't silently search forever.
_MAX_BUCKET_SEARCH = int(timedelta(hours=4).total_seconds() // _CALL_WITHIN_SLOT_SPACING)  # 192


def _bucket_index(dt: datetime) -> int:
    """
    Epoch-relative 75s bucket index for dt.

    SQLite (used in unit tests) returns naive datetimes for DateTime(timezone=True)
    columns even though they were stored as UTC-aware — normalize before
    subtracting so this doesn't crash. Every datetime in this system is UTC by
    convention, so a naive value is always assumed to already be UTC.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int((dt - _EPOCH).total_seconds() // _CALL_WITHIN_SLOT_SPACING)


def _bucket_start(index: int) -> datetime:
    """Wall-clock start time of the given epoch-relative bucket."""
    return _EPOCH + timedelta(seconds=index * _CALL_WITHIN_SLOT_SPACING)


# Priority campaign for the bump logic below (spec/21). New Lead is rare
# (<2% of volume) but time-sensitive; Cold Lead is the overwhelming majority
# and not time-sensitive, so New Lead may displace a pending Cold Lead job
# from a contested slot. Comparison is case-insensitive, matching every
# other campaign_name check in this codebase (e.g. the pause-flag checks
# just below in launch_outbound_call_job).
_PRIORITY_CAMPAIGN = "new lead"


def _bump_lower_priority_job(session, job, *, start_bucket: int, end_bucket: int, occupied: dict) -> None:
    """
    Move a displaced pending job to the next free bucket.

    Single bump only (spec/21 — Kes's explicit decision, given Cold Lead's
    volume share makes cascading/starvation risk from this negligible in
    practice): this never recurses to bump whatever bucket it lands on —
    it always searches forward for a bucket that is *actually free*, the
    same search every other job in this module uses, so a bump can never
    create a new collision as a side effect of resolving one.

    Uses a version-checked UPDATE (claim.py's optimistic-concurrency
    pattern) rather than a raw update, so this is safe if a worker claims
    `job` between this function reading it and writing the new run_at — in
    that race, rowcount is 0 and the bump is simply skipped (the job is no
    longer pending, so it no longer needs to move).
    """
    from sqlalchemy import update

    from app.models.scheduled_job import ScheduledJob

    for bucket in range(start_bucket, end_bucket):
        if bucket in occupied:
            continue
        new_run_at = _bucket_start(bucket)
        result = session.execute(
            update(ScheduledJob)
            .where(ScheduledJob.id == job.id, ScheduledJob.version == job.version)
            .values(run_at=new_run_at, version=job.version + 1, updated_at=datetime.now(tz=timezone.utc))
        )
        if result.rowcount == 0:
            logger.info(
                "_bump_lower_priority_job: version conflict on job %s — already claimed "
                "elsewhere, no longer needs bumping",
                job.id,
            )
            return
        logger.info(
            "_bump_lower_priority_job: displaced job %s (campaign=%r) to %s to make room "
            "for a priority (%s) job",
            job.id, (job.payload_json or {}).get("campaign_name"),
            new_run_at.isoformat(), _PRIORITY_CAMPAIGN,
        )
        return

    logger.warning(
        "_bump_lower_priority_job: no free bucket in search range for job %s — leaving it in place",
        job.id,
    )


def _compute_window_run_at(session, window_start: datetime, *, campaign_name: str | None = None) -> datetime:
    """
    Find the next free 75-second bucket at or after window_start.

    Buckets are aligned to a fixed global epoch (_EPOCH) rather than to
    window_start itself, so every call — however it was scheduled — competes
    for the same grid. A bucket counts as occupied if any pending/claimed
    launch_outbound_call job's actual run_at falls inside it. This includes
    lead-requested exact-time callbacks (app/core/intent_actions.py), whose
    run_at is set directly to the lead's requested time and is never itself
    moved by this function — it simply reserves whichever bucket it happens
    to land in, and calls computed here route around it. At most one call is
    placed per bucket, preserving the "4 calls per 5-minute window, 75s
    apart" pacing while actually preventing collisions instead of just
    approximating spacing via a count (the previous implementation counted
    pending jobs and did arithmetic assuming they were all placed on this
    same grid, which broke silently the moment an arbitrary-timestamp
    callback entered the same pool).

    campaign_name (spec/21): when this normalizes to "new lead", the search
    is priority-aware — if the earliest candidate bucket is held by a
    *pending* job from a lower-priority campaign, that job is bumped (see
    _bump_lower_priority_job) and this bucket is returned immediately.
    Claimed/running jobs and jobs already at New Lead priority are never
    bumped — the search just continues forward past them, identical to the
    non-priority path. Omitting campaign_name (the default, None) preserves
    the exact prior behavior with no priority awareness at all.

    Searches up to 4 hours ahead (_MAX_BUCKET_SEARCH buckets). If that
    entire range is already fully occupied — implausible under any
    realistic load, it would require ~192 simultaneous pending calls — falls
    back to the bucket immediately after the search range and logs a
    warning rather than looping indefinitely.
    """
    from sqlalchemy import select, text

    from app.models.scheduled_job import ScheduledJob

    # spec/29: serialize bucket allocation. Without this, concurrent schedulers
    # (a burst of GHL New/Cold Lead webhooks, each in its own transaction) each
    # read the same "free bucket" snapshot and all write to it — observed
    # 2026-09-10 as 14 launch jobs in a single 5-minute window against a cap of
    # 4. The xact lock is held to commit/rollback, covering the read, the
    # priority-bump decision, and the caller's insert. Postgres only; SQLite
    # tests are single-threaded so the ladder assertions still hold unlocked.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": _BUCKET_ALLOC_LOCK_KEY}
        )

    is_priority = (campaign_name or "").strip().lower() == _PRIORITY_CAMPAIGN

    # Ceiling: never return a time before window_start — and never in the past.
    # _slot_aware_run_at floors `now + delay` to the 5-minute boundary, which is
    # already in the past whenever delay is small or the scheduler is running
    # behind. Without the `now` clamp, the search starts on a past bucket whose
    # earlier jobs have since `completed` (so they no longer count as occupied),
    # and a fresh burst of quick re-schedules all pile onto that same past
    # timestamp → fire at once. Observed 2026-09-10: 6 launch jobs stacked on a
    # 4-minute-old 5-minute boundary.
    now = datetime.now(tz=timezone.utc)
    start_bucket = max(
        int(-(-(window_start - _EPOCH).total_seconds() // _CALL_WITHIN_SLOT_SPACING)),
        int(-(-(now - _EPOCH).total_seconds() // _CALL_WITHIN_SLOT_SPACING)),
    )
    end_bucket = start_bucket + _MAX_BUCKET_SEARCH

    existing_jobs = session.scalars(
        select(ScheduledJob).where(
            ScheduledJob.job_type == "launch_outbound_call",
            ScheduledJob.status.in_(["pending", "claimed"]),
            ScheduledJob.run_at >= _bucket_start(start_bucket),
            ScheduledJob.run_at < _bucket_start(end_bucket),
        )
    ).all()
    occupied = {_bucket_index(j.run_at): j for j in existing_jobs}

    for bucket in range(start_bucket, end_bucket):
        occupant = occupied.get(bucket)
        if occupant is None:
            return _bucket_start(bucket)

        if is_priority and occupant.status == "pending":
            occupant_campaign = (occupant.payload_json or {}).get("campaign_name", "")
            if occupant_campaign.strip().lower() != _PRIORITY_CAMPAIGN:
                _bump_lower_priority_job(
                    session, occupant,
                    start_bucket=bucket + 1, end_bucket=end_bucket, occupied=occupied,
                )
                return _bucket_start(bucket)
        # Occupied by a claimed/running job, by another New Lead job, or by
        # a pending lower-priority job when this job isn't priority itself
        # — search forward, same as the non-priority path.

    logger.warning(
        "_compute_window_run_at: no free bucket in %d-bucket search window starting %s "
        "— falling back to first bucket past the search range",
        _MAX_BUCKET_SEARCH, window_start.isoformat(),
    )
    return _bucket_start(end_bucket)


def calls_launched_today(
    session, contact_id: str, phone: str, day_start_utc: datetime, exclude_job_id: str | None = None,
) -> int:
    """Calls already placed to this lead since `day_start_utc` (completed launch jobs; the
    job's updated_at is when it finished launching)."""
    from sqlalchemy import func, or_, select

    from app.models.scheduled_job import ScheduledJob

    ids = [i for i in {contact_id, phone} if i]
    clauses = [ScheduledJob.entity_id.in_(ids)]
    clauses += [ScheduledJob.payload_json["contact_id"].as_string().in_(ids)]
    q = select(func.count()).select_from(ScheduledJob).where(
        ScheduledJob.job_type == "launch_outbound_call",
        ScheduledJob.status == "completed",
        ScheduledJob.updated_at >= day_start_utc,
        or_(*clauses),
    )
    if exclude_job_id:
        q = q.where(ScheduledJob.id != exclude_job_id)
    return int(session.scalar(q) or 0)


def daily_cap_deferral(
    session, settings, *, job, payload: dict, contact_id: str, phone: str, campaign_name: str,
    contact_tz: str, now: datetime,
) -> datetime | None:
    """
    Hard daily call cap (spec/33). Returns None when the call may proceed, or the run_at the
    job must be deferred to (the open of the campaign window on the lead's NEXT local day)
    when the lead has already been called `max_calls_per_lead_per_day` times today.
    Lead-requested callbacks are exempt. A cap of 0 or less disables the check.
    """
    from app.core.app_config import get_int
    from app.core.call_policy import (
        DEFAULT_MAX_CALLS_PER_DAY,
        is_lead_requested_callback,
        local_day_start_utc,
        next_local_day_start_utc,
    )
    from app.core.campaign_schedule import next_active_window_start

    if is_lead_requested_callback(payload):
        return None
    cap = get_int("max_calls_per_lead_per_day", session, settings, DEFAULT_MAX_CALLS_PER_DAY)
    if cap <= 0:
        return None
    made = calls_launched_today(
        session, contact_id, phone, local_day_start_utc(now, contact_tz), exclude_job_id=job.id
    )
    if made < cap:
        return None
    next_open = next_active_window_start(
        campaign_name, next_local_day_start_utc(now, contact_tz), settings, contact_tz, session, holidays=True
    )
    run_at = _compute_window_run_at(session, next_open, campaign_name=campaign_name)
    logger.info(
        "launch_outbound_call_job: daily call cap reached (%d/%d today) - deferring to next day | "
        "contact_id=%s campaign=%s job_id=%s rescheduled_for=%s",
        made, cap, contact_id, campaign_name, job.id, run_at.isoformat(),
    )
    return run_at


def _is_do_not_call(session, contact_id: str) -> bool:
    """True if lead_state.do_not_call is set for this contact. False if no row exists."""
    from sqlalchemy import select

    from app.models.lead_state import LeadState

    if not contact_id:
        return False
    value = session.scalars(
        select(LeadState.do_not_call).where(LeadState.contact_id == contact_id)
    ).first()
    return bool(value)


_SPAM_LIKELY_TAG = "spam likely"


def _has_spam_likely_tag(contact_id: str, settings) -> bool:
    """
    True if the contact's live GHL record carries a "spam likely" tag.

    Reads GHL directly (this signal only lives in GHL, not lead_state).
    Fails open — any lookup problem (non-GHL contact_id, GHL outage, bad
    response shape) logs a warning and returns False rather than blocking
    outbound calling on a GHL read. Matches the non-fatal GHL-read pattern
    used elsewhere (e.g. create_crm_task's contact fetch).
    """
    if not contact_id:
        return False

    stripped = contact_id.replace(" ", "").replace("-", "").replace("+", "")
    if stripped.isdigit():
        # Phone-derived contact_id, not a real GHL contact ID — nothing to look up.
        return False

    try:
        from app.adapters.ghl import GHLClient

        ghl = GHLClient(settings=settings)
        record = ghl.get_contact(contact_id)
        tags = record.get("contact", {}).get("tags", []) or []
        return any(str(t).strip().lower() == _SPAM_LIKELY_TAG for t in tags)
    except Exception as exc:
        logger.warning(
            "_has_spam_likely_tag: GHL contact fetch failed (failing open) | "
            "contact_id=%s: %s",
            contact_id, exc,
        )
        return False



def _lead_campaign_name(session, contact_id: str) -> str | None:
    """The lead's own campaign from lead_state, for jobs queued without one (older callbacks); None when unknown. Never raises."""
    try:
        from sqlalchemy import select

        from app.models.lead_state import LeadState

        return session.scalars(select(LeadState.campaign_name).where(LeadState.contact_id == contact_id)).first() or None
    except Exception:
        return None


def _availability_note(session, settings) -> str:
    """"LIVE STATUS" block for this call's prompt: who can take a live transfer right now (spec/39). Never raises - on any
    problem the call goes out with the stored prompt unchanged rather than not at all."""
    try:
        from app.core.app_config import get_str
        from app.core.staff_availability import availability_block

        return availability_block(
            datetime.now(tz=timezone.utc),
            get_str("admissions_assistants", session, settings, ""),
            get_str("ipbc_assistants", session, settings, ""),
            get_str("support_staff_roster", session, settings, ""),
            callback_only=get_str("transfer_callback_only_teams", session, settings, "admissions,support"),
            live_people=get_str("transfer_live_people", session, settings, "balamurali,balakrishna"),
        )
    except Exception as exc:
        logger.warning("launch_outbound_call_job: availability note skipped: %s", exc)
        return ""


def _shared_agent_staff_block(session, settings) -> str:
    """The staff block for the shared voice agent (spec/57 C5): live names and shifts from the dashboard settings.
    The payments person is read from `ipbc_payment_assistants`, the key the Settings page really saves (the older
    `ipbc_assistants` is only a fallback)."""
    from app.core.app_config import get_str
    from app.core.shared_voice_staff import staff_block

    payments = get_str("ipbc_payment_assistants", session, settings, "") or get_str("ipbc_assistants", session, settings, "")
    return staff_block(
        datetime.now(tz=timezone.utc),
        get_str("admissions_assistants", session, settings, ""),
        payments,
        get_str("support_staff_roster", session, settings, ""),
    )


def _record_new_lead_off_cancel(session, job) -> None:
    """Durable trace of a New Lead call cancelled because New Lead is off (the INFO log is not kept). Never raises."""
    try:
        import uuid

        from app.models.audit import AuditLog

        session.add(AuditLog(
            id=str(uuid.uuid4()), entity_type="scheduled_job", entity_id=str(job.id),
            action="new_lead_call_cancelled", operator_id="system",
            context_json={"reason": "new_lead_off", "lead": str((job.payload_json or {}).get("contact_id") or job.entity_id)},
            created_at=datetime.now(tz=timezone.utc)))
        session.flush()
    except Exception as exc:
        logger.warning("launch_outbound_call_job: could not record the New Lead cancel: %s", exc)


def _campaign_days(campaign_name, settings, session) -> frozenset[int] | None:
    """The days this campaign may call (Cold Lead: Monday to Friday), or None when unreadable (GHL's days then apply)."""
    try:
        from app.core.campaign_schedule import _get_window

        days = _get_window(campaign_name or "", settings, session)[0]
        return frozenset(int(d) for d in days) or None
    except Exception as exc:  # noqa: BLE001 - never block a call on this; the campaign window check still runs
        logger.warning("launch_outbound_call_job: campaign days unreadable: %s", type(exc).__name__)
        return None


def _cancel_running_job(session, job) -> None:
    """End this worker's own RUNNING job as 'cancelled' (claim.cancel_job only cancels pending or claimed jobs)."""
    from sqlalchemy import update as _update

    from app.models.scheduled_job import ScheduledJob as _SJ

    session.execute(
        _update(_SJ).where(_SJ.id == job.id, _SJ.status == "running")
        .values(status="cancelled", version=job.version + 1, updated_at=datetime.now(tz=timezone.utc))
    )
    session.flush()


def _record_not_dialable(session, job, campaign_name, reasons) -> None:
    """Durable trace of a call not handed to GHL because GHL cannot dial the number (invalid, or outside the callable
    countries). Reports count these rows. Never raises; never stores the number beyond Cora's own lead id."""
    try:
        import uuid

        from app.models.audit import AuditLog

        session.add(AuditLog(
            id=str(uuid.uuid4()), entity_type="scheduled_job", entity_id=str(job.id),
            action="shared_voice_not_dialable", operator_id="system",
            context_json={"reasons": list(reasons), "campaign": campaign_name or "",
                          "lead": str((job.payload_json or {}).get("contact_id") or job.entity_id)},
            created_at=datetime.now(tz=timezone.utc)))
        session.flush()
    except Exception as exc:
        logger.warning("launch_outbound_call_job: could not record the not-dialable call: %s", exc)


_SHARED_AGENT_HOLD_SECONDS = 300  # GHL writes not live: wait and re-check (a short loop would spam the log)


def _hand_off_to_shared_agent(session, job, settings, flags, *, contact_id, phone, campaign_name, job_id) -> None:
    """spec/57: place this New Lead or Cold Lead call through the GHL shared voice agent instead of Synthflow.

    Runs AFTER every check and after the shadow-mode block, with the job already 'running'. Every outcome ends the job
    one way or another (completed, released to pending, or failed); exactly one dialer places a given call. Never writes
    a phone number to a log or exception."""
    from app.adapters.ghl import GHLClient
    from app.core.shared_voice_content import build_content
    from app.services.shared_voice_handoff import HandoffRequest, hand_off_call

    try:
        # Inside the try: a broken wording file or an unfilled placeholder must surface, never be sent.
        content = build_content(campaign_name, _shared_agent_staff_block(session, settings))
        request = HandoffRequest(
            job_id=job_id, purpose=content.purpose, organization=content.organization, script=content.script,
            facts=content.facts, contact_id=contact_id or "", phone=phone or "", campaign_name=campaign_name or "",
        )
        with GHLClient(settings=settings) as client:
            # spec/57 C4: GHL's window and enabled days, and one call per contact per 24 hours. A held job is never
            # dropped and never expires (Kes, 2026-12-02): it comes back when the rule allows and re-runs every check.
            from app.core.app_config import get_str
            from app.core.shared_agent_schedule import parse_schedule
            from app.services.shared_agent_preflight import check_preflight

            schedule = parse_schedule(
                get_str("shared_agent_active_days", session, settings, "0,1,2,3,4,5,6"),
                get_str("shared_agent_active_start_hour", session, settings, "10"),
                get_str("shared_agent_active_end_hour", session, settings, "20"),
            )
            pre = check_preflight(session, client, request, schedule,
                                  campaign_days=_campaign_days(campaign_name, settings, session))
            if pre.action == "defer":
                wait = max(60, int((pre.defer_until - datetime.now(tz=timezone.utc)).total_seconds()) + 1)
                logger.info(
                    "launch_outbound_call_job: shared agent held | job_id=%s reason=%s until=%s",
                    job_id, pre.reason, pre.defer_until.isoformat(),
                )
                release_job_to_pending(session, job, defer_seconds=wait)
                session.commit()
                return
            from app.core.phone_region import DEFAULT_CALLABLE, parse_allowed

            callable_regions = parse_allowed(
                get_str("shared_agent_callable_countries", session, settings, DEFAULT_CALLABLE))
            result = hand_off_call(session, client, flags, request, callable_regions=callable_regions)
    except Exception as exc:     # a bug or an unreadable setting must not lose the job silently
        logger.exception("launch_outbound_call_job: shared voice handoff crashed | job_id=%s", job_id)
        create_exception(
            session, type="shared_voice_handoff_failed", severity="critical",
            context={"job_id": job_id, "error": type(exc).__name__}, entity_type="lead", entity_id=contact_id,
        )
        fail_job(session, job, reason=type(exc).__name__)
        session.commit()
        raise

    status = result.status
    logger.info(
        "launch_outbound_call_job: shared voice handoff | job_id=%s status=%s reasons=%s reference=%s",
        job_id, status, result.reasons, result.reference,
    )
    if status in ("handed_to_ghl", "already_handed"):
        if status == "handed_to_ghl" and result.verified_written is False:
            # Escalation (spec/57 section 4): the value GHL holds is not what we wrote; the call may say the wrong thing.
            create_exception(
                session, type="shared_voice_readback_mismatch", severity="critical",
                context={"job_id": job_id, "reference": result.reference}, entity_type="lead", entity_id=contact_id,
            )
        complete_job(session, job)
    elif status == "in_progress":
        release_job_to_pending(session, job, defer_seconds=60)     # another worker holds this job's handoff
    elif status == "shadow":
        # GHL writes are not live, so this dialer cannot place the call. Not Synthflow: the operator chose the shared agent.
        logger.warning("launch_outbound_call_job: shared agent chosen but GHL writes are not live — holding | job_id=%s", job_id)
        release_job_to_pending(session, job, defer_seconds=_SHARED_AGENT_HOLD_SECONDS)
    elif status == "not_dialable":
        # GHL cannot dial this number (invalid, or outside the callable countries) and would refuse it without a trace
        # Cora can read. Nothing was written to GHL. Cancelled with the reason recorded; no alert (one cause, many
        # leads: Kes's one-alert-per-problem rule). Allowing a country later is the app_config setting
        # shared_agent_callable_countries.
        _cancel_running_job(session, job)
        _record_not_dialable(session, job, campaign_name, result.reasons)
    elif status == "refused":
        # Retrying cannot help (no such contact, no phone, bad request): visible, not retried.
        create_exception(
            session, type="shared_voice_handoff_refused", severity="warning",
            context={"job_id": job_id, "reasons": result.reasons}, entity_type="lead", entity_id=contact_id,
        )
        fail_job(session, job, reason=",".join(result.reasons))
    else:  # failed: GHL error; the handoff row is reconciled on retry
        create_exception(
            session, type="shared_voice_handoff_failed", severity="critical",
            context={"job_id": job_id, "reasons": result.reasons}, entity_type="lead", entity_id=contact_id,
        )
        fail_job(session, job, reason=",".join(result.reasons))
        session.commit()
        raise RuntimeError("shared voice handoff failed: " + ",".join(result.reasons))
    session.commit()


def launch_outbound_call_job(job_id: str) -> None:
    """
    Worker job: invoke Synthflow Make Call workflow.

    Reads job payload, checks campaign active window in the caller's local
    timezone, then calls SynthflowClient.launch_new_lead_call(). Call
    completion arrives via webhook callback.
    """
    settings = get_settings()
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("launch_outbound_call_job: already claimed | job_id=%s", job_id)
            return

        # ── System pause check ────────────────────────────────────────────────
        from app.core.mode_flags import get_mode_flags
        flags = get_mode_flags(session, settings)
        if flags.system_paused:
            logger.info(
                "launch_outbound_call_job: system paused — releasing | job_id=%s", job_id
            )
            release_job_to_pending(session, job)
            session.commit()
            return

        # ── Outbound campaign pause check ─────────────────────────────────────
        # Holds New Lead and Cold Lead jobs while Inbound continues normally.
        if flags.outbound_campaigns_paused:
            _campaign = ((job.payload_json or {}).get("campaign_name") or "").strip().lower()
            if _campaign in ("new lead", "cold lead"):
                logger.info(
                    "launch_outbound_call_job: outbound campaigns paused — releasing | "
                    "campaign=%r job_id=%s", _campaign, job_id,
                )
                release_job_to_pending(session, job, defer_seconds=60)
                session.commit()
                return

        # ── Cold Lead-only campaign pause check ───────────────────────────────
        # Holds only Cold Lead jobs while New Lead and Inbound continue normally.
        if flags.cold_lead_campaign_paused:
            _campaign = ((job.payload_json or {}).get("campaign_name") or "").strip().lower()
            if _campaign == "cold lead":
                logger.info(
                    "launch_outbound_call_job: cold lead campaign paused — releasing | "
                    "campaign=%r job_id=%s", _campaign, job_id,
                )
                release_job_to_pending(session, job, defer_seconds=60)
                session.commit()
                return

        # ── Campaign dialer switches: "off" (spec/57) ──────────────────────────
        # new_lead_dialer / cold_lead_dialer == "off": nobody places that campaign's calls. Held (not cancelled) like
        # the pause switches so no lead is dropped. Sits here, before the guards that call GHL, so a held job costs no
        # GHL lookups every 60 seconds. The campaign is read the same way the dial code below reads it (payload first,
        # then the lead's stored campaign), because jobs from voicemail retries or requeues can lack campaign_name.
        from app.core import new_lead_dialer as _nld
        _off = _nld.off_campaigns(flags)
        if _off:
            _p = job.payload_json or {}
            _campaign = _p.get("campaign_name") or _lead_campaign_name(
                session, _p.get("contact_id") or _p.get("phone_number", "")
            )
            if _nld.campaign_key(_campaign) == _nld.NEW_LEAD and _nld.NEW_LEAD in _off:
                # New Lead Off means the campaign is stopped (Kes, 2026-12-04): a New Lead call that still reaches
                # here (a retry or follow-up booked earlier) is cancelled, never held. Held calls were re-timed every
                # minute and jammed the call spreader, which stalled Cold Lead calls. Never falls through to a dialer.
                from app.worker import claim as _claim
                logger.info(
                    "launch_outbound_call_job: New Lead is off — cancelling | campaign=%r job_id=%s",
                    _campaign, job_id,
                )
                _claim.cancel_job(session, job.id)
                _record_new_lead_off_cancel(session, job)
                session.commit()
                return
            if _nld.campaign_key(_campaign) in _off:
                logger.info(
                    "launch_outbound_call_job: campaign dialer is off — releasing | "
                    "campaign=%r job_id=%s", _campaign, job_id,
                )
                release_job_to_pending(session, job, defer_seconds=60)
                session.commit()
                return

        # Load payload before mark_running so the window check can cancel
        # the job while it is still in 'claimed' status (cancel_job requires
        # pending or claimed).
        payload = job.payload_json or {}
        phone = payload.get("phone_number", "")
        lead_name = payload.get("lead_name", "")
        campaign_name = payload.get("campaign_name") or _lead_campaign_name(session, payload.get("contact_id") or phone) or "New_Lead"
        correlation_id = payload.get("correlation_id", job_id)
        contact_id = payload.get("contact_id") or phone

        # ── Blocked dial-number guard ─────────────────────────────────────────
        # Prevents dialing Synthflow agent numbers or other system phones that
        # were accidentally enrolled as leads (e.g. test contacts in GHL).
        _blocked = {
            n.strip()
            for n in (settings.blocked_dial_numbers or "").split(",")
            if n.strip()
        }
        if phone in _blocked:
            logger.error(
                "launch_outbound_call_job: phone is on blocked list — cancelling | "
                "phone=%s contact_id=%s job_id=%s",
                phone, contact_id, job_id,
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            create_exception(
                session,
                type="blocked_dial_number",
                severity="critical",
                context={"phone": phone, "contact_id": contact_id, "job_id": job_id},
                entity_type="lead",
                entity_id=contact_id,
            )
            session.commit()
            return

        # ── Do-not-call guard (belt-and-suspenders with enter_campaign) ────────
        # lead_state.do_not_call was never checked before dialing — a
        # previously-known, separately-tracked gap (see PROGRESS.md,
        # 2026-07-15 session) closed here. Catches jobs already scheduled
        # before do_not_call was set, or entered via a path other than
        # enter_campaign().
        if _is_do_not_call(session, contact_id):
            # Logged, not raised as an exception — see enter_campaign()'s
            # matching guard: a do_not_call suppression is expected list churn
            # (GHL re-triggers already-worked contacts), not a dashboard alert.
            logger.warning(
                "launch_outbound_call_job: do_not_call set — cancelling | "
                "contact_id=%s job_id=%s campaign=%s",
                contact_id, job_id, campaign_name,
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── "Not interested" cool-off / wrong number (spec/36) ─────────────────
        # Catches jobs scheduled before the person said no, or by a path that skips enter_campaign(). A call the lead
        # asked for afterwards still goes. A reply waiting for review holds the call for a day instead of dropping it.
        from app.core.call_policy import is_lead_requested_callback
        from app.services import stop_memory

        hold = stop_memory.contact_hold(session, settings, contact_id, phone)
        if hold is not None and (hold.kind == "wrong_number" or not is_lead_requested_callback(payload)):
            logger.warning(
                "launch_outbound_call_job: %s — %s | contact_id=%s job_id=%s",
                hold.reason, "holding" if hold.kind == "review" else "cancelling", contact_id, job_id,
            )
            if hold.kind == "review":
                release_job_to_pending(session, job, defer_seconds=86400)
            else:
                from app.core.intent_actions import _cancel_contact_jobs
                from app.worker.claim import cancel_job
                cancel_job(session, job.id)
                _cancel_contact_jobs(session, contact_id, exclude_job_id=job.id)
            session.commit()
            return

        # ── "spam likely" GHL tag guard ─────────────────────────────────────────
        # lead_state has no concept of GHL's own tags — this reads GHL live at
        # dial time to catch contacts GHL (or a carrier-side spam flag synced
        # into GHL) has already tagged, independent of Cora's own do_not_call
        # state. See PROGRESS.md 2026-07-17 finding #3.
        # Logged, not raised as an exception (revised 2026-09-11, see PROGRESS.md
        # — same treatment as the do_not_call / enrolled-student / urgent-escalation
        # guards): expected suppression an operator can't action, not a dashboard
        # alert. The log line is the audit trail.
        if _has_spam_likely_tag(contact_id, settings):
            logger.warning(
                "launch_outbound_call_job: 'spam likely' GHL tag — cancelling | "
                "contact_id=%s job_id=%s",
                contact_id, job_id,
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── Opt-out call gate (spec/39) ─────────────────────────────────────────
        # Reads the lead's live GHL record: do-not-disturb, Call DND, or an opt-out tag ("do not contact", "do not
        # call again", "not interested"...) stops the call. Fails CLOSED when GHL cannot be read. Kill switch:
        # app_config call_gate_enabled=false.
        from app.services import call_gate

        if call_gate.enabled(session, settings):
            gate = call_gate.check(session, settings, contact_id, job_id=job_id)
            if gate.action == "block":
                call_gate.apply_block(session, job, contact_id, gate)
                session.commit()
                return
            if gate.action in ("defer", "give_up"):
                if gate.action == "give_up":
                    from app.worker.claim import cancel_job

                    cancel_job(session, job.id)
                    create_exception(
                        session,
                        type="call_gate_lookup_failed",
                        severity="warning",
                        context={"contact_id": contact_id, "job_id": job_id, "error": gate.reason},
                        entity_type="lead",
                        entity_id=contact_id,
                    )
                else:
                    release_job_to_pending(session, job, defer_seconds=call_gate.RETRY_SECONDS)
                session.commit()
                return

        # ── Urgent-escalation guard (belt-and-suspenders with enter_campaign) ──
        # Catches jobs that were already scheduled before an escalation
        # happened, or jobs from paths other than enter_campaign() (nurture
        # scheduler, voicemail-tier retries).
        from app.core.escalation_guard import check_urgent_unresolved
        escalation = check_urgent_unresolved(session, contact_id)
        if escalation is not None:
            # Logged, not raised as an exception — same treatment as the
            # do_not_call guard above: expected suppression an operator can't
            # action, not a dashboard alert. The log line is the audit trail.
            logger.warning(
                "launch_outbound_call_job: urgent unresolved escalation — cancelling | "
                "contact_id=%s job_id=%s detected_intent=%s call_time=%s",
                contact_id, job_id,
                escalation["detected_intent"], escalation["call_time"],
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── Attempt cap (spec/54) ──────────────────────────────────────────────
        # At most 6 lifetime AI attempts per person (with an AI-class guarantee and a 10% uncapped holdout). Database
        # only, so it runs before the guards that call GHL. Cancels the job; fails open.
        # A call the LEAD asked for (callback, exact-time callback, transfer request) is exempt, as it is from the daily cap
        # (app/core/call_policy.py): refusing a person who asked to be called would be wrong.
        from app.core.attempt_cap import check_attempt_cap
        from app.core.call_policy import is_lead_requested_callback
        capped = None if is_lead_requested_callback(payload) else check_attempt_cap(session, phone or contact_id, settings)
        if capped is not None:
            logger.warning(
                "launch_outbound_call_job: attempt cap reached — cancelling | "
                "contact_id=%s job_id=%s lifetime=%s since_era=%s cap=%s",
                contact_id, job_id, capped["lifetime"], capped["since_era"], capped["cap"],
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── Enrolled-student guard (belt-and-suspenders with enter_campaign) ──
        # spec/27. Catches jobs scheduled before this guard shipped, or from
        # paths other than enter_campaign() (nurture scheduler, voicemail-tier
        # retries). Reads GHL live by phone; fails open. Logged with its
        # reason, NOT raised as an exception — see enter_campaign()'s matching
        # guard: a student suppression is expected GHL list churn until the
        # GHL-side fix lands, nothing for an operator to action.
        from app.core.student_guard import check_is_student
        student = check_is_student(phone or contact_id, settings)
        if student is not None:
            logger.warning(
                "launch_outbound_call_job: contact is a student — cancelling | "
                "contact_id=%s job_id=%s reason=%s matched_tags=%s",
                contact_id, job_id,
                student["classification_source"], student["matched_tags"],
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── Explorer guard (spec/51) ───────────────────────────────────────────
        # Explorer sign-ups are Rose's and Taiwo's, never Cora's AI campaigns. Checked again here (not only at
        # enter_campaign) because the "ai explorer" tag can land after GHL sends the webhook, and because the
        # 45-day cold-lead cycle re-sends people. Reads GHL live by phone; fails open.
        from app.core.explorer_guard import check_is_explorer
        explorer = check_is_explorer(phone or contact_id, settings)
        if explorer is not None:
            logger.warning(
                "launch_outbound_call_job: contact is an Explorer sign-up — cancelling | "
                "contact_id=%s job_id=%s matched_tags=%s",
                contact_id, job_id, explorer["matched_tags"],
            )
            from app.worker.claim import cancel_job
            cancel_job(session, job.id)
            session.commit()
            return

        # ── Campaign active-window check (live mode only) ─────────────────────
        # Shadow mode skips this — no real outbound action is taken so there
        # is nothing to defer.
        if not flags.shadow_mode_enabled:
            from app.core.campaign_schedule import (
                get_contact_timezone,
                is_campaign_active,
                next_active_window_start,
            )
            from app.worker.claim import cancel_job
            from app.worker.scheduler import schedule_job

            now = datetime.now(tz=timezone.utc)
            contact_tz = get_contact_timezone(session, contact_id, settings)
            if not is_campaign_active(campaign_name, now, settings, contact_tz, session, holidays=True):
                next_open = next_active_window_start(
                    campaign_name, now, settings, contact_tz, session, holidays=True
                )
                run_at = _compute_window_run_at(session, next_open, campaign_name=campaign_name)
                logger.info(
                    "launch_outbound_call_job: outside active window — deferring | "
                    "campaign=%s contact_tz=%s job_id=%s rescheduled_for=%s slot_offset_s=%d",
                    campaign_name, contact_tz, job_id, run_at.isoformat(),
                    int((run_at - next_open).total_seconds()),
                )
                cancel_job(session, job.id)
                schedule_job(
                    session=session,
                    job_type="launch_outbound_call",
                    entity_type=job.entity_type,
                    entity_id=job.entity_id,
                    run_at=run_at,
                    payload=payload,
                )
                return

            # ── Hard daily call cap (spec/33): max 2 calls per lead per local day ──
            cap_run_at = daily_cap_deferral(
                session, settings, job=job, payload=payload, contact_id=contact_id,
                phone=phone, campaign_name=campaign_name, contact_tz=contact_tz, now=now,
            )
            if cap_run_at is not None:
                cancel_job(session, job.id)
                schedule_job(
                    session=session,
                    job_type="launch_outbound_call",
                    entity_type=job.entity_type,
                    entity_id=job.entity_id,
                    run_at=cap_run_at,
                    payload=payload,
                )
                return

        mark_running(session, job)

        # ── Shadow mode: log and skip the real Synthflow call ─────────────────
        if flags.shadow_mode_enabled:
            from app.worker.shadow import log_shadow_action
            log_shadow_action(
                session,
                contact_id=contact_id,
                action_type="outbound_call",
                payload={
                    "run_at": job.run_at.isoformat() if job.run_at else None,
                    "campaign": campaign_name,
                    "phone": phone,
                    "lead_name": lead_name,
                    "correlation_id": correlation_id,
                },
            )
            complete_job(session, job)
            return

        # ── Dialer choice (spec/57) ────────────────────────────────────────────
        # After every check and the shadow block above. New Lead and Cold Lead each go to the shared voice agent only
        # when their own switch says so AND the lead is on their own test list. Inbound always stays on Synthflow.
        _dialer = _nld.dialer_for(flags, campaign_name, contact_id, phone)
        if _dialer == _nld.SHARED_VOICE_AGENT:
            _hand_off_to_shared_agent(
                session, job, settings, flags,
                contact_id=contact_id, phone=phone, campaign_name=campaign_name, job_id=job_id,
            )
            return

        try:
            from app.adapters.synthflow import SynthflowClient

            client = SynthflowClient(settings=settings)
            result = client.launch_new_lead_call(
                phone=phone,
                lead_name=lead_name,
                campaign_name=campaign_name,
                availability_note=_availability_note(session, settings),
                metadata={
                    "correlation_id": correlation_id,
                    "job_id": job_id,
                    "source": payload.get("source", "e2e_test_harness"),
                },
            )
            logger.info(
                "launch_outbound_call_job: Synthflow call launched | "
                "correlation_id=%s job_id=%s result=%s",
                correlation_id, job_id, result,
            )
            complete_job(session, job)

        except Exception as exc:
            logger.exception(
                "launch_outbound_call_job: error | job_id=%s: %s", job_id, exc
            )
            create_exception(
                session,
                type="outbound_launch_failed",
                severity="critical",
                context={
                    "job_id": job_id,
                    "correlation_id": correlation_id,
                    "error": str(exc),
                },
                entity_type="lead",
                entity_id=contact_id,
            )
            fail_job(session, job, reason=str(exc))
            session.commit()
            raise
