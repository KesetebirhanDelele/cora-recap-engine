"""
Worker service entrypoint — Phase 6.

Starts RQ workers for all defined queues and registers job functions.
Canonical job state lives in Postgres; Redis/RQ is the execution rail only.

Queue topology:
  default         — process_call_event, process_voicemail_tier
  ai              — run_call_analysis / classify_call_event
  callbacks       — create_crm_task, send_student_summary, launch_outbound_call,
                    write_conversation_log, write_internal_comment_note
  retries         — retry_failed_job
  quality         — staff_call_quality_scan (long-running; isolated so it
                    never blocks call processing — spec/29)
  sheet_mirror    — sync_sheet_rows (Phase 9, out of scope)

Worker role selection (WORKER_ROLE env var):
  default    — listens on the default queue; owns the scheduler loop and
               startup tasks (nurture scheduler, metrics scheduler).
               Only ONE role should own these to avoid duplicate enqueues.
  ai         — listens on the ai queue; runs OpenAI analysis jobs.
  callbacks  — listens on the callbacks queue; runs GHL/Synthflow jobs.
  retries    — listens on the retries queue; isolated from live job traffic.
  quality    — listens on the quality queue; runs the staff call-quality scan.
  all        — listens on all queues (default for single-process deployments
               and backwards-compatible local runs). Also owns scheduler loop.

Worker class selection:
  Windows: SimpleWorker (thread-based; fork() unavailable on Windows)
  Linux/macOS: Worker (fork-based; better isolation for production)

Job recovery:
  On worker startup, any scheduled_jobs with status='pending' and
  run_at <= now are re-enqueued. This handles Redis clears and restarts.
  Only the scheduler-host role (default / all) runs this recovery loop.

Claim/lease:
  Each job function atomically claims its ScheduledJob row before executing.
  Workers that crash mid-job leave a claimed row with an expiring lease.
  The recovery loop detects expired leases and resets them to 'pending'.
"""
from __future__ import annotations

import logging
import os
import platform
import sys
import threading
import time
from datetime import datetime, timezone

import app.compat  # noqa: F401 — Windows fork→spawn patch; must precede rq imports

from app.config import get_settings

logger = logging.getLogger(__name__)

# Maps job_type → settings attribute that holds the queue name.
# Used by the scheduler loop to route due jobs to the correct RQ queue.
_JOB_QUEUE_ATTRS: dict[str, str] = {
    "process_call_event":    "rq_default_queue",
    "process_voicemail_tier": "rq_default_queue",
    "launch_outbound_call":  "rq_callback_queue",
    "run_call_analysis":     "rq_ai_queue",
    "classify_call_event":   "rq_ai_queue",
    "create_crm_task":       "rq_callback_queue",
    "send_student_summary":  "rq_callback_queue",
    "update_lead_state":     "rq_default_queue",
    "run_nurture_scheduler": "rq_default_queue",
    "send_sms":              "rq_default_queue",
    "send_email":            "rq_default_queue",
    "collect_metrics":            "rq_default_queue",
    "update_ghl_after_vm_message": "rq_callback_queue",
    "write_conversation_log":     "rq_callback_queue",
    "write_internal_comment_note": "rq_callback_queue",
    "rebalance_call_slots":       "rq_default_queue",
    "auto_webhook_recovery":      "rq_default_queue",
    "staff_call_quality_scan":    "rq_quality_queue",
    "ai_cold_lead_tagging_scan":  "rq_quality_queue",
    "explorer_queue_sync":        "rq_quality_queue",
    "signup_intake_sync":         "rq_default_queue",
    "explorer_insights_daily":    "rq_quality_queue",
    "holiday_calendar_sync":      "rq_default_queue",
    "ingest_shared_voice_call":   "rq_default_queue",
    "shared_transfer_notice":     "rq_callback_queue",
}

# Per-job-type RQ work-horse timeout override, in seconds. Omitted job types
# use RQ's default (180s). staff_call_quality_scan legitimately runs longer
# (GHL conversation discovery pagination + OpenAI scoring for up to 20
# messages/cycle) — without this override RQ kills it mid-run, the Postgres
# claim is never released cleanly, and the job retries from scratch forever
# once its lease expires (spec/29, observed 2026-09-10).
_JOB_TIMEOUT_SECONDS: dict[str, int] = {
    "staff_call_quality_scan": 900,
    # A full paginated /contacts/search sweep across this location's ~15,700
    # contacts plus one tag-write per match (up to ai_cold_lead_tagging_
    # batch_cap per cycle) can run well past RQ's 180s default — same
    # failure mode as staff_call_quality_scan above (spec/29, spec/31).
    "ai_cold_lead_tagging_scan": 1800,
    "explorer_queue_sync": 900,
    "signup_intake_sync": 600,
    "explorer_insights_daily": 2400,   # up to ~200 AI call reads (spec/60)
}

# Maps WORKER_ROLE value → list of settings attributes for the queues to listen on.
# "all" preserves the original single-worker topology for local/dev use.
_ROLE_QUEUE_ATTRS: dict[str, list[str]] = {
    "default":   ["rq_default_queue"],
    "ai":        ["rq_ai_queue"],
    "callbacks": ["rq_callback_queue"],
    "retries":   ["rq_retry_queue"],
    "quality":   ["rq_quality_queue"],
    "all": [
        "rq_default_queue",
        "rq_ai_queue",
        "rq_callback_queue",
        "rq_retry_queue",
        "rq_quality_queue",
        "rq_sheet_mirror_queue",
    ],
}


def _run_scheduler_loop(
    job_type_queues: dict,
    job_registry: dict,
    interval_seconds: int = 30,
) -> None:
    """
    Background daemon thread: scan Postgres for due pending jobs and enqueue in RQ.

    Runs every interval_seconds. Picks up:
      - Future-dated jobs whose run_at has now passed (e.g. voicemail retry calls)
      - Jobs that survived a Redis clear or worker restart

    This is the component that makes delayed scheduling work. schedule_job() only
    enqueues in RQ immediately when run_at <= now at creation time. For future jobs
    (run_at = now + N minutes), this loop is what eventually triggers them.
    """
    from sqlalchemy import select

    from app.db import get_sync_session
    from app.models.scheduled_job import ScheduledJob
    from app.worker.claim import get_worker_id
    from app.worker.scheduler import enqueue_now

    logger.info("scheduler_loop: started | interval=%ds", interval_seconds)

    while True:
        try:
            with get_sync_session() as session:
                # Recover jobs abandoned by crashed workers before scanning for
                # due jobs — so recovered rows become immediately eligible.
                from app.worker.claim import recover_expired_claims
                recovered = recover_expired_claims(session, worker_id=get_worker_id())
                if recovered:
                    session.commit()

                now = datetime.now(tz=timezone.utc)
                due_jobs = session.scalars(
                    select(ScheduledJob)
                    .where(
                        ScheduledJob.status == "pending",
                        ScheduledJob.run_at <= now,
                    )
                    .limit(100)
                ).all()

                if due_jobs:
                    logger.info("scheduler_loop: found %d due job(s)", len(due_jobs))

                for job in due_jobs:
                    rq_queue = job_type_queues.get(job.job_type)
                    job_func = job_registry.get(job.job_type)

                    if rq_queue is None or job_func is None:
                        logger.warning(
                            "scheduler_loop: no handler for job_type=%r | job_id=%s",
                            job.job_type, job.id,
                        )
                        continue

                    enqueue_now(
                        session, job, rq_queue, job_func,
                        job_timeout=_JOB_TIMEOUT_SECONDS.get(job.job_type),
                    )

        except Exception as exc:
            logger.exception("scheduler_loop: error | %s", exc)

        time.sleep(interval_seconds)


def get_queues_for_role(role: str, settings=None) -> list[str]:
    """Return the list of RQ queue names for the given worker role."""
    if settings is None:
        settings = get_settings()
    attrs = _ROLE_QUEUE_ATTRS.get(role, _ROLE_QUEUE_ATTRS["all"])
    return [getattr(settings, attr) for attr in attrs]


def get_queues() -> list[str]:
    """Return all queue names. Kept for backwards compatibility."""
    return get_queues_for_role("all")


def get_job_registry() -> dict[str, object]:
    """Return mapping of job_type → job function for the worker dispatcher."""
    from app.worker.jobs.ai_jobs import classify_call_event, run_call_analysis
    from app.worker.jobs.call_processing import process_call_event
    from app.worker.jobs.channel_jobs import send_email_job, send_sms_job
    from app.worker.jobs.conversation_log_jobs import write_conversation_log
    from app.worker.jobs.internal_comment_jobs import write_internal_comment_note
    from app.worker.jobs.crm_jobs import create_crm_task, send_student_summary, update_ghl_after_vm_message
    from app.worker.jobs.lifecycle_jobs import update_lead_state
    from app.worker.jobs.metrics_jobs import collect_metrics_job
    from app.worker.jobs.nurture_scheduler import run_nurture_scheduler
    from app.worker.jobs.outbound_jobs import launch_outbound_call_job
    from app.worker.jobs.slot_rebalancer import rebalance_call_slots_job
    from app.worker.jobs.staff_call_quality_jobs import staff_call_quality_scan_job
    from app.worker.jobs.ai_cold_lead_tagging_jobs import ai_cold_lead_tagging_scan_job
    from app.worker.jobs.explorer_queue_jobs import explorer_queue_sync_job
    from app.worker.jobs.signup_intake_jobs import signup_intake_sync_job
    from app.worker.jobs.explorer_insights_jobs import explorer_insights_daily_job
    from app.worker.jobs.holiday_calendar_jobs import holiday_calendar_sync_job
    from app.worker.jobs.shared_transfer_jobs import shared_transfer_notice_job
    from app.worker.jobs.shared_voice_jobs import ingest_shared_voice_call_job
    from app.worker.jobs.voicemail_jobs import process_voicemail_tier
    from app.worker.jobs.webhook_recovery_jobs import auto_webhook_recovery_job

    return {
        "process_call_event": process_call_event,
        "run_call_analysis": run_call_analysis,        # backwards compat
        "classify_call_event": classify_call_event,    # canonical name
        "process_voicemail_tier": process_voicemail_tier,
        "launch_outbound_call": launch_outbound_call_job,
        # Feature 2+3: CRM / recap delivery
        "create_crm_task": create_crm_task,
        "send_student_summary": send_student_summary,
        # Feature 4: lead lifecycle
        "update_lead_state": update_lead_state,
        # Nurture graduation
        "run_nurture_scheduler": run_nurture_scheduler,
        # Channel delivery stubs
        "send_sms": send_sms_job,
        "send_email": send_email_job,
        # Dashboard metrics collection
        "collect_metrics": collect_metrics_job,
        # GHL post-voicemail update
        "update_ghl_after_vm_message": update_ghl_after_vm_message,
        # GHL Marketplace OAuth: call-log write to Conversations (spec/19, spec/20)
        "write_conversation_log": write_conversation_log,
        # GHL InternalComment: transcript + recording link into Conversations
        "write_internal_comment_note": write_internal_comment_note,
        # Automatic slot rebalancer
        "rebalance_call_slots": rebalance_call_slots_job,
        # Auto webhook recovery
        "auto_webhook_recovery": auto_webhook_recovery_job,
        # Staff (sales rep / support staff) call quality analysis (spec/23)
        "staff_call_quality_scan": staff_call_quality_scan_job,
        # AI cold lead tagging — daily batch job (spec/31)
        "ai_cold_lead_tagging_scan": ai_cold_lead_tagging_scan_job,
        # Explorer call queue — nightly tagging (spec/49); no-op while flag is off
        "explorer_queue_sync": explorer_queue_sync_job,
        # Refactored sign-up intake summary - hourly (spec/40)
        "signup_intake_sync": signup_intake_sync_job,
        # Explorer conversation insights - daily read of new Explorer calls (spec/60); no-op while flag is off
        "explorer_insights_daily": explorer_insights_daily_job,
        # Official federal holiday calendar - daily (spec/56)
        "holiday_calendar_sync": holiday_calendar_sync_job,
        # Read the result of a call handed to the GHL shared voice agent (spec/57 C6)
        "ingest_shared_voice_call": ingest_shared_voice_call_job,
        # Email the staff member a shared agent call was transferred to, remind once (spec/57 C7)
        "shared_transfer_notice": shared_transfer_notice_job,
    }


def run() -> None:
    """Start RQ workers listening on queues determined by WORKER_ROLE.

    WORKER_ROLE controls which queues this process listens on and whether it
    owns the scheduler loop. Only the 'default' and 'all' roles run the
    scheduler loop — running it in every process would cause duplicate RQ
    enqueues for the same pending Postgres jobs (safe due to claim/lease, but
    wasteful and noisy in logs).

    Set WORKER_ROLE=all (or omit it) for local single-process runs.
    In production, start separate processes with distinct roles.
    """
    role = os.environ.get("WORKER_ROLE", "all").lower()
    if role not in _ROLE_QUEUE_ATTRS:
        logger.error(
            "Unknown WORKER_ROLE=%r — valid values: %s",
            role, ", ".join(_ROLE_QUEUE_ATTRS),
        )
        sys.exit(1)

    settings = get_settings()
    queues = get_queues_for_role(role, settings)

    # Only the default/all role owns the scheduler loop and startup tasks.
    # This prevents multiple processes from racing to enqueue the same jobs.
    is_scheduler_host = role in ("default", "all")

    logger.info(
        "Cora worker starting | env=%s role=%s queues=%s shadow_mode=%s scheduler_host=%s",
        settings.app_env,
        role,
        queues,
        settings.shadow_mode_enabled,
        is_scheduler_host,
    )

    if is_scheduler_host:
        # Ensure the periodic nurture scheduler has a pending job on startup.
        try:
            from app.worker.jobs.nurture_scheduler import ensure_scheduled
            ensure_scheduled(settings)
            logger.info("Nurture scheduler ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure nurture scheduler on startup: %s", exc)

        # Ensure the metrics collection job is scheduled on startup.
        try:
            from app.worker.jobs.metrics_jobs import start_metrics_scheduler
            start_metrics_scheduler()
            logger.info("Metrics scheduler ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure metrics scheduler on startup: %s", exc)

        # Ensure the call-slot rebalancer is scheduled on startup.
        try:
            from app.worker.jobs.slot_rebalancer import start_slot_rebalancer
            start_slot_rebalancer()
            logger.info("Slot rebalancer ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure slot rebalancer on startup: %s", exc)

        # Ensure the auto webhook recovery job is scheduled on startup.
        try:
            from app.worker.jobs.webhook_recovery_jobs import start_webhook_recovery_scheduler
            start_webhook_recovery_scheduler()
            logger.info("Webhook recovery scheduler ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure webhook recovery scheduler on startup: %s", exc)

        # Ensure the staff call quality scan is scheduled on startup (spec/23).
        try:
            from app.worker.jobs.staff_call_quality_jobs import start_staff_call_quality_scanner
            start_staff_call_quality_scanner()
            logger.info("Staff call quality scanner ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure staff call quality scanner on startup: %s", exc)

        # Ensure the AI cold lead tagging scan is scheduled on startup (spec/31).
        try:
            from app.worker.jobs.ai_cold_lead_tagging_jobs import start_ai_cold_lead_tagging_scanner
            start_ai_cold_lead_tagging_scanner()
            logger.info("AI cold lead tagging scanner ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure AI cold lead tagging scanner on startup: %s", exc)

        # Ensure the Explorer call queue sync is scheduled on startup (spec/49).
        try:
            from app.worker.jobs.explorer_queue_jobs import start_explorer_queue_sync
            start_explorer_queue_sync()
            logger.info("Explorer queue sync ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure Explorer queue sync on startup: %s", exc)

        # Ensure the hourly sign-up intake sync is scheduled on startup (spec/40).
        try:
            from app.worker.jobs.signup_intake_jobs import start_signup_intake_sync
            start_signup_intake_sync()
            logger.info("Sign-up intake sync ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure sign-up intake sync on startup: %s", exc)

        # Ensure the daily Explorer conversation insights job is scheduled on startup (spec/60).
        try:
            from app.worker.jobs.explorer_insights_jobs import start_explorer_insights_daily
            start_explorer_insights_daily()
            logger.info("Explorer insights job ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure Explorer insights job on startup: %s", exc)

        # Ensure the daily federal holiday calendar sync is scheduled on startup (spec/56).
        try:
            from app.worker.jobs.holiday_calendar_jobs import start_holiday_calendar_sync
            start_holiday_calendar_sync()
            logger.info("Holiday calendar sync ensured on startup")
        except Exception as exc:
            logger.warning("Could not ensure holiday calendar sync on startup: %s", exc)

    try:
        import redis
        from rq import Queue, SimpleWorker, Worker

        url = (
            settings.redis_url
            or f"redis://{settings.redis_host}:{settings.redis_port}/{settings.redis_db}"
        )
        # rediss:// (SSL) connections to Redis Cloud require ssl_cert_reqs=None
        # to bypass certificate hostname verification — common with Redis Cloud
        # endpoints that use self-signed or intermediate CA certs.
        ssl_kwargs = {"ssl_cert_reqs": None} if url.startswith("rediss://") else {}
        # Explicit username/password settings override any credentials embedded
        # in REDIS_URL (e.g. Redis Cloud URLs that omit auth or use defaults).
        auth_kwargs: dict = {}
        if settings.redis_username:
            auth_kwargs["username"] = settings.redis_username
        if settings.redis_password:
            auth_kwargs["password"] = settings.redis_password
        redis_conn = redis.from_url(url, **ssl_kwargs, **auth_kwargs)

        qs = [Queue(name=q, connection=redis_conn) for q in queues]

        if is_scheduler_host:
            # Build a full queue map across ALL queue names so the scheduler
            # loop can route any job type to its target queue — regardless of
            # which queues this worker process actually listens on.
            all_queue_names = get_queues_for_role("all", settings)
            all_queues_map = {
                name: Queue(name=name, connection=redis_conn)
                for name in all_queue_names
            }
            registry = get_job_registry()
            job_type_queues = {
                jt: all_queues_map.get(getattr(settings, attr, settings.rq_default_queue))
                for jt, attr in _JOB_QUEUE_ATTRS.items()
            }

            # Start the scheduler polling loop in a daemon thread.
            # This picks up delayed jobs (e.g. voicemail retries) once run_at arrives.
            t = threading.Thread(
                target=_run_scheduler_loop,
                args=(job_type_queues, registry),
                daemon=True,
                name="cora-scheduler-loop",
            )
            t.start()
            logger.info("Scheduler loop started (daemon thread)")

        # Windows does not support fork(); use SimpleWorker (thread-based).
        # Linux/macOS use the standard fork-based Worker for better isolation.
        worker_cls = SimpleWorker if platform.system() == "Windows" else Worker
        logger.info("Worker class: %s (platform=%s)", worker_cls.__name__, platform.system())

        worker = worker_cls(qs, connection=redis_conn)
        worker.work()

    except Exception as exc:
        logger.exception("Worker failed to start: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    run()
