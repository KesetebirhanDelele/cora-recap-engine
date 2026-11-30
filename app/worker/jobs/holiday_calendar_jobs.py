"""
Daily federal holiday calendar sync job (spec/56). Worker lifecycle only; the work is in
app/services/holiday_calendar_sync.py. Same claim/run/complete-or-fail/reschedule lifecycle as the other daily jobs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_SCHEDULE_INTERVAL_SECONDS = 86400  # daily
_JOB_TYPE = "holiday_calendar_sync"


def holiday_calendar_sync_job(job_id: str) -> None:
    from app.config import get_settings
    from app.db import get_sync_session
    from app.services.holiday_calendar_sync import sync_federal_calendar, unreadable_extra_dates
    from app.worker.claim import claim_job, complete_job, fail_job, get_worker_id, mark_running
    from app.worker.exceptions import create_exception

    settings = get_settings()

    with get_sync_session() as session:
        job = claim_job(session, job_id=job_id, worker_id=get_worker_id())
        if job is None:
            logger.info("holiday_calendar_sync: could not claim job_id=%s - skipping", job_id)
            return
        mark_running(session, job)
        session.commit()

        def raise_exception(kind: str, context: dict) -> None:
            create_exception(
                session, type=kind, severity="warning", context={"job_id": job_id, **context},
                entity_type="system", entity_id=_JOB_TYPE,
            )

        try:
            result = sync_federal_calendar(session, settings, datetime.now(tz=timezone.utc))
            logger.info(
                "holiday_calendar_sync: status=%s reason=%s new_dates=%s",
                result.status, result.reason, result.new_dates,
            )
            if result.alert and result.new_dates:
                raise_exception("holiday_calendar_new_date", {"new_no_call_dates": result.new_dates})
            elif result.alert:
                raise_exception("holiday_calendar_sync_failed", {"status": result.status, "reason": result.reason})
            invalid = unreadable_extra_dates(session, settings)
            if invalid:
                raise_exception("holiday_extra_dates_unreadable", {"unreadable_entries": invalid})
            complete_job(session, job)
            session.commit()
        except Exception as exc:
            logger.error("holiday_calendar_sync: failed: %s", exc, exc_info=True)
            session.rollback()
            fail_job(session, job, reason=str(exc))
            raise_exception("holiday_calendar_sync_failed", {"error": str(exc)[:300]})
            session.commit()
        finally:
            _reschedule(session)
            session.commit()


def _reschedule(session: Session) -> None:
    """Queue tomorrow's run unless one is already waiting (a retried job must not create a second daily chain)."""
    from app.worker.scheduler import schedule_job

    if _pending_job_id(session):
        return
    schedule_job(
        session=session, job_type=_JOB_TYPE, entity_type="system", entity_id=_JOB_TYPE,
        run_at=datetime.now(tz=timezone.utc) + timedelta(seconds=_SCHEDULE_INTERVAL_SECONDS),
        payload={"_scheduled_by": "self"},
    )


def _pending_job_id(session: Session) -> str | None:
    row = session.execute(
        text("SELECT id FROM scheduled_jobs WHERE job_type = :t AND status = 'pending' LIMIT 1"), {"t": _JOB_TYPE},
    ).fetchone()
    return row[0] if row else None


def start_holiday_calendar_sync() -> None:
    """Enqueue the first run (immediately). Call once from worker startup."""
    from app.db import get_sync_session
    from app.worker.scheduler import schedule_job

    with get_sync_session() as session:
        if _pending_job_id(session):
            return
        schedule_job(
            session=session, job_type=_JOB_TYPE, entity_type="system", entity_id=_JOB_TYPE,
            run_at=datetime.now(tz=timezone.utc), payload={"_scheduled_by": "startup"},
        )
        session.commit()
