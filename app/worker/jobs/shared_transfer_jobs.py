"""
Worker job: one stage of the staff notice for a shared voice agent transfer (spec/57 C7). Lifecycle plumbing only; the
logic is in app/services/shared_transfer_notice.py.
"""
from __future__ import annotations

import logging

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

_PAUSED_RETRY_SECONDS = 60
_SHADOW_RETRY_SECONDS = 900


def shared_transfer_notice_job(job_id: str) -> None:
    from app.adapters.ghl import GHLClient
    from app.core.mode_flags import get_mode_flags
    from app.services.shared_transfer_notice import run_notice

    settings = get_settings()
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("shared_transfer_notice: already claimed | job_id=%s", job_id)
            return
        flags = get_mode_flags(session, settings)
        if flags.system_paused or flags.shadow_mode_enabled or not flags.ghl_writes_enabled:
            defer = _PAUSED_RETRY_SECONDS if flags.system_paused else _SHADOW_RETRY_SECONDS
            release_job_to_pending(session, job, defer_seconds=defer)
            session.commit()
            return
        mark_running(session, job)
        session.commit()      # the claim must survive a rollback in the error path below
        payload = job.payload_json or {}
        call_event_id = str(payload.get("call_event_id") or "")
        try:
            with GHLClient(settings=settings) as client:
                outcome = run_notice(session, settings, payload, ghl=client)
            logger.info("shared_transfer_notice | job_id=%s stage=%s outcome=%s reasons=%s",
                        job_id, payload.get("stage"), outcome.status, outcome.reasons)
            if outcome.status == "failed":
                create_exception(
                    session, type="shared_transfer_notice_failed", severity="warning",
                    context={"call_event_id": call_event_id, "stage": payload.get("stage"), "reasons": outcome.reasons},
                    entity_type="call", entity_id=call_event_id or job_id,
                )
            complete_job(session, job)
            session.commit()
        except Exception as exc:
            session.rollback()
            logger.exception("shared_transfer_notice: crashed | job_id=%s", job_id)
            create_exception(
                session, type="shared_transfer_notice_failed", severity="warning",
                context={"call_event_id": call_event_id, "error": type(exc).__name__},
                entity_type="call", entity_id=call_event_id or job_id,
            )
            fail_job(session, job, reason=type(exc).__name__)
            session.commit()
            raise
