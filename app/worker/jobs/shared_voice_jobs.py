"""
Worker job: read the result of one call handed to the GHL shared voice agent (spec/57 C6).

One job per handoff (created when the call is handed off). It looks for the call log; if GHL has not produced it yet
the job schedules itself again with a growing delay, up to 36 hours, then raises one warning. All logic is in
app/services/shared_voice_ingest.py; this is lifecycle plumbing only.
"""
from __future__ import annotations

import logging
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.db import get_sync_session
from app.worker.claim import claim_job, complete_job, get_worker_id, mark_running
from app.worker.exceptions import create_exception

logger = logging.getLogger(__name__)

_CRASH_RETRY_SECONDS = 900
_ALERT_ON_CRASH_ATTEMPTS = (3, 12)      # tell someone about a repeated crash, not on every retry


def _callable_regions(session, settings) -> frozenset[str]:
    """The countries GHL may call (app_config shared_agent_callable_countries; default US), as the dial job reads it."""
    from app.core.phone_region import DEFAULT_CALLABLE, parse_allowed

    try:
        from app.core.app_config import get_str

        return parse_allowed(get_str("shared_agent_callable_countries", session, settings, DEFAULT_CALLABLE))
    except Exception:  # noqa: BLE001 - unreadable setting: the default (US only)
        return parse_allowed(None)


def ingest_shared_voice_call_job(job_id: str) -> None:
    from app.adapters.ghl import GHLClient
    from app.services.shared_voice_ingest import INGEST_JOB_TYPE, ingest_handoff_result
    from app.worker.scheduler import schedule_job

    settings = get_settings()
    worker_id = get_worker_id()

    with get_sync_session() as session:
        job = claim_job(session, job_id, worker_id=worker_id)
        if job is None:
            logger.info("ingest_shared_voice_call: already claimed | job_id=%s", job_id)
            return
        mark_running(session, job)
        session.commit()     # the claim must survive a rollback in the error path below
        payload = job.payload_json or {}
        handoff_job_id = str(payload.get("handoff_job_id") or "")
        attempt = int(payload.get("attempt") or 0)
        delay: int | None = None
        crashed = False

        agent_id = (getattr(settings, "ghl_shared_voice_agent_id", None) or "").strip()
        if not agent_id:
            logger.warning("ingest_shared_voice_call: GHL_SHARED_VOICE_AGENT_ID is not set, accepting any agent's call log")

        conv_key = (getattr(settings, "ghl_conversations_api_key", None) or "").strip()
        if not conv_key:
            logger.warning("ingest_shared_voice_call: GHL_CONVERSATIONS_API_KEY is not set, unanswered calls cannot be read")

        try:
            with ExitStack() as stack:
                client = stack.enter_context(GHLClient(settings=settings))
                # Unanswered calls live only in the conversation, which needs the conversations-scoped token.
                conv_client = (stack.enter_context(GHLClient(settings=settings, api_key_override=conv_key))
                               if conv_key else None)
                outcome = ingest_handoff_result(
                    session, client, handoff_job_id, now=datetime.now(timezone.utc), attempt=attempt, agent_id=agent_id,
                    conversations_client=conv_client, callable_regions=_callable_regions(session, settings),
                )
            logger.info("ingest_shared_voice_call | handoff_job_id=%s attempt=%d outcome=%s reasons=%s",
                        handoff_job_id, attempt, outcome.status, outcome.reasons)
            if outcome.status == "waiting":
                delay = outcome.delay_seconds
            elif outcome.status == "gave_up":
                create_exception(
                    session, type="shared_voice_no_result", severity="warning",
                    context={"handoff_job_id": handoff_job_id, "reasons": outcome.reasons},
                    entity_type="handoff", entity_id=handoff_job_id,
                )
        except Exception as exc:     # never let the chain die: a lost reader means a lost call result
            session.rollback()
            crashed = True
            delay = _CRASH_RETRY_SECONDS
            logger.exception("ingest_shared_voice_call: crashed | handoff_job_id=%s attempt=%d", handoff_job_id, attempt)
            if attempt in _ALERT_ON_CRASH_ATTEMPTS:
                create_exception(
                    session, type="shared_voice_ingest_failed", severity="warning",
                    context={"handoff_job_id": handoff_job_id, "attempt": attempt, "error": type(exc).__name__},
                    entity_type="handoff", entity_id=handoff_job_id,
                )

        if delay is not None:
            schedule_job(
                session=session, job_type=INGEST_JOB_TYPE, entity_type="handoff", entity_id=handoff_job_id,
                run_at=datetime.now(timezone.utc) + timedelta(seconds=delay),
                payload={"handoff_job_id": handoff_job_id, "attempt": attempt + 1},
            )
        complete_job(session, job)
        session.commit()
        if crashed:
            logger.warning("ingest_shared_voice_call: rescheduled after a crash | handoff_job_id=%s", handoff_job_id)
