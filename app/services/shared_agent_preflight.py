"""
Pre-send rules for the GHL shared voice agent (spec/57, chunk C4).

Run by the dial job just before it hands a call to GHL. Writing the call fields IS the call, and GHL has its own limits:
it dials only inside its window and on its enabled days, and allows ONE call per contact per day across ALL agents (a
second is held for the next day, and may then speak stale content or never connect). So Cora holds the job instead of
sending. A held job is never dropped and never expires (Kes, 2026-12-02): it comes back at the time returned here and
re-runs every check, including the contact-local window and the holiday pause.

Order, cheapest first, each step can only DEFER (never cancel):
  1. GHL window and enabled days (Central)                        - no I/O
  2. another handoff for this lead outstanding or within 24 hours - database
  3. a Voice AI call to this contact in the last 24 hours, any agent - one GHL read; a read error holds the job

A replay of a job that was already handed off skips 2 and 3 (its own call must not block itself); a retry after a failed
write skips 2 and 3 as well but still honours 1.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core.shared_agent_schedule import (
    ONE_CALL_PER_CONTACT_HOURS,
    Schedule,
    blocked_until_from_logs,
    next_day_open,
    next_open,
    too_late_for_today,
)
from app.models.scheduled_job import ScheduledJob
from app.models.shared_voice_handoff import SharedVoiceHandoff
from app.services.shared_voice_handoff import HandoffRequest, resolve_ghl_contact

logger = logging.getLogger(__name__)

GHL_READ_RETRY_SECONDS = 600
OUTSTANDING_RECHECK_SECONDS = 1800
_OUTSTANDING_MAX_HOURS = 36                 # same patience as the after-call reader (spec/57 C6)


@dataclass(frozen=True)
class Preflight:
    action: str                             # "go" | "defer"
    defer_until: datetime | None = None
    reason: str = ""                        # short stable code


GO = Preflight("go")


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def check_preflight(
    session: Session, client, request: HandoffRequest, schedule: Schedule, *, now: datetime | None = None,
    campaign_days: frozenset[int] | set[int] | None = None,
) -> Preflight:
    """`campaign_days`: the days the campaign itself may call (Cold Lead: Monday to Friday). A held call only ever comes
    back on a day that both GHL and the campaign allow, so a Friday-evening call goes to Monday, not Saturday."""
    now = now or datetime.now(timezone.utc)
    if campaign_days:
        both = frozenset(schedule.days) & frozenset(campaign_days)
        if both:
            schedule = replace(schedule, days=both)

    own = session.scalars(select(SharedVoiceHandoff).where(SharedVoiceHandoff.job_id == request.job_id)).first()
    if own is not None and own.status == "handed_to_ghl":
        return GO                           # replay of a call already handed off: nothing will be written, let it finish

    # 1. GHL's own window and enabled days
    opens = next_open(schedule, now)
    if opens is not None:
        return Preflight("defer", opens, "outside_ghl_window")

    # 1b. Past the last handoff time (6:45 PM Central, for every call): GHL would ring it after 8 PM Eastern or hold it
    #     until the next morning, weekends included. It goes to the next allowed window (Kes, 2026-12-05).
    if too_late_for_today(schedule, now):
        return Preflight("defer", next_day_open(schedule, now), "too_late_for_ghl_today")

    if own is not None:
        return GO                           # a retry of the SAME call is never blocked by its own earlier attempt

    # 2. another handoff for this lead (matched through its dial job's lead id)
    lead_id = request.contact_id.strip() or request.phone.strip()
    if lead_id:
        blocked = _blocked_by_other_handoff(session, lead_id, request.job_id, now)
        if blocked is not None:
            return blocked

    # 3. any Voice AI call to this contact in the last 24 hours, whoever made it
    try:
        ghl_contact_id, problems = resolve_ghl_contact(client, request)
        if problems:
            return GO                       # the handoff itself reports why it cannot proceed (no contact, no phone...)
        logs = client.list_voice_call_logs(page_size=20, contact_id=ghl_contact_id)
    except GHLError as exc:
        logger.warning("shared agent preflight: GHL read failed, holding the job | job_id=%s code=%s",
                       request.job_id, getattr(exc, "status_code", None))
        return Preflight("defer", now + timedelta(seconds=GHL_READ_RETRY_SECONDS), "ghl_read_failed")
    until = blocked_until_from_logs(logs, now, ONE_CALL_PER_CONTACT_HOURS)
    if until is not None:
        return Preflight("defer", until, "contact_called_in_last_24h")
    return GO


def _blocked_by_other_handoff(session: Session, lead_id: str, job_id: str, now: datetime) -> Preflight | None:
    rows = session.execute(
        select(SharedVoiceHandoff)
        .join(ScheduledJob, ScheduledJob.id == SharedVoiceHandoff.job_id)
        .where(ScheduledJob.entity_id == lead_id, SharedVoiceHandoff.job_id != job_id,
               SharedVoiceHandoff.status.in_(("pending", "handed_to_ghl")))
    ).scalars().all()
    until: datetime | None = None
    reason = ""
    for r in rows:
        stamp = _aware(r.written_at) or _aware(r.created_at) or now
        age = now - stamp
        outstanding = r.status == "handed_to_ghl" and not r.ghl_call_id and not r.error and age < timedelta(hours=_OUTSTANDING_MAX_HOURS)
        if age < timedelta(hours=ONE_CALL_PER_CONTACT_HOURS) or outstanding or r.status == "pending":
            candidate = stamp + timedelta(hours=ONE_CALL_PER_CONTACT_HOURS)
            if (outstanding or r.status == "pending") and candidate <= now:
                candidate = now + timedelta(seconds=OUTSTANDING_RECHECK_SECONDS)
            if until is None or candidate > until:
                until, reason = candidate, "another_call_outstanding" if (outstanding or r.status == "pending") else "contact_called_in_last_24h"
    return Preflight("defer", until, reason) if until else None
