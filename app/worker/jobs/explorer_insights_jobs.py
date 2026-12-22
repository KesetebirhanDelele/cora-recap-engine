"""
Explorer conversation insights job - daily read of new Explorer calls (spec/60).

Same claim / run / complete-or-fail / reschedule lifecycle as signup_intake_sync_job. The work lives in
app/services/explorer_insights.py::run_insights_cycle(); this module is worker-lifecycle plumbing only.
Runs at 14:00 UTC, after the Explorer queue (about 13:15 UTC). Does nothing while explorer_insights_enabled is off.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_RUN_HOUR_UTC = 14
_CLAIM_LEASE_SECONDS = 2400         # up to ~200 AI reads; a stuck claim self-heals in 40 min
_JOB_TYPE = "explorer_insights_daily"


def next_run_at(now: datetime) -> datetime:
    """The next 14:00 UTC strictly after now."""
    run = now.astimezone(timezone.utc).replace(hour=_RUN_HOUR_UTC, minute=0, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


def explorer_insights_daily_job(job_id: str) -> None:
    from app.config import get_settings
    from app.db import get_sync_session
    from app.worker.claim import claim_job, complete_job, fail_job, get_worker_id, mark_running
    from app.worker.exceptions import create_exception

    settings = get_settings()
    with get_sync_session() as session:
        job = claim_job(session, job_id=job_id, worker_id=get_worker_id(), lease_seconds=_CLAIM_LEASE_SECONDS)
        if job is None:
            logger.info("explorer_insights_daily: could not claim job_id=%s - skipping", job_id)
            return
        mark_running(session, job)
        session.commit()
        try:
            from app.services.explorer_insights import run_insights_cycle
            counts = run_insights_cycle(session, settings)
            logger.info("explorer_insights_daily: %s", counts)
            if counts.get("errors"):
                create_exception(
                    session, type="explorer_insights_read_errors", context={"job_id": job.id, **counts},
                    severity="warning", entity_type="system", entity_id=_JOB_TYPE,
                )
            complete_job(session, job)
            session.commit()
        except Exception as exc:
            logger.error("explorer_insights_daily: failed: %s", exc, exc_info=True)
            session.rollback()
            fail_job(session, job, reason=str(exc))
            create_exception(
                session, type="explorer_insights_failed", context={"job_id": job.id, "error": str(exc)},
                severity="warning", entity_type="system", entity_id=_JOB_TYPE,
            )
            session.commit()
        finally:
            _reschedule(session)
            session.commit()


def _reschedule(session: Session) -> None:
    from app.worker.scheduler import schedule_job

    schedule_job(
        session=session, job_type=_JOB_TYPE, entity_type="system", entity_id=_JOB_TYPE,
        run_at=next_run_at(datetime.now(tz=timezone.utc)), payload={"_scheduled_by": "self"},
    )


def start_explorer_insights_daily() -> None:
    """Enqueue the first job at the next 14:00 UTC. Call once from worker startup; does nothing if one is pending."""
    from app.db import get_sync_session
    from app.worker.scheduler import schedule_job

    with get_sync_session() as session:
        existing = session.execute(text(
            "SELECT id FROM scheduled_jobs WHERE job_type = :t AND status = 'pending' LIMIT 1"), {"t": _JOB_TYPE}).fetchone()
        if existing:
            logger.info("start_explorer_insights_daily: job already pending (id=%s) - skipping", existing[0])
            return
        schedule_job(
            session=session, job_type=_JOB_TYPE, entity_type="system", entity_id=_JOB_TYPE,
            run_at=next_run_at(datetime.now(tz=timezone.utc)), payload={"_scheduled_by": "startup"},
        )
        session.commit()
        logger.info("start_explorer_insights_daily: job enqueued")
