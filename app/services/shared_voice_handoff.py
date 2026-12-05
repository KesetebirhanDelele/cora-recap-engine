"""
Hand a call to the GHL shared voice agent (spec/57 C2).

Cora never dials on this path. It writes four custom fields on the lead's GHL contact (purpose, organization, script,
facts - facts LAST, with a unique reference appended); a GHL workflow reacts to the change in `call_facts` and starts the
Voice AI call. So the write IS the call, and every rule below exists to make sure it happens at most once per dial job:

  * a `shared_voice_handoffs` row is claimed (unique per job id) and committed BEFORE the GHL write;
  * a retry of the same job never writes again if the reference already landed in GHL;
  * a second worker that loses the claim returns `in_progress` and writes nothing;
  * the write is refused unless outbound calls are live (`shadow_mode_enabled` false) AND GHL writes are live.

Nothing calls this module until spec/57 C3 wires the dial step. Reference implementation of the recipe (field order,
unique reference, read-back, exact contact lookup): `C:\\Users\\keset\\sharedvoiceagent` (read-only; not imported).
Phone numbers, emails and names are never logged or stored here (the table holds contact ids, references and codes).
"""
from __future__ import annotations

import logging
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core.phone_region import INVALID, OUTSIDE, not_dialable_reason, parse_allowed
from app.models.shared_voice_handoff import SharedVoiceHandoff

logger = logging.getLogger(__name__)

# Custom field names in GHL (Contact object). The key must equal the name. Order = order written; facts LAST.
FIELD_PURPOSE = "call_purpose"
FIELD_ORGANIZATION = "call_organization"
FIELD_SCRIPT = "call_script"
FIELD_FACTS = "call_facts"
FIELD_ORDER = ("purpose", "organization", "script", "facts")
FIELD_NAMES = {
    "purpose": FIELD_PURPOSE,
    "organization": FIELD_ORGANIZATION,
    "script": FIELD_SCRIPT,
    "facts": FIELD_FACTS,
}

# UNVERIFIED: GHL's real stored-length limit for a Multi line field (spec/57 section 7). The read-back catches a cut-short value.
MAX_FIELD_CHARS = 4000

# A 'pending' row younger than this may belong to a worker that is still writing: do not touch it.
PENDING_GRACE_SECONDS = 120

STATUS_PENDING = "pending"
STATUS_HANDED = "handed_to_ghl"
STATUS_FAILED = "failed"
STATUS_NOT_DIALABLE = "not_dialable"      # returned only: no row, nothing written (GHL cannot call the number)


def is_not_dialable(reasons: list[str]) -> bool:
    return any(r == INVALID or r.startswith(OUTSIDE) for r in reasons)


@dataclass(frozen=True)
class HandoffRequest:
    job_id: str                 # the dial job (scheduled_jobs.id): the idempotency key
    purpose: str                # what the call is about, one short sentence
    organization: str           # who the AI says it calls for
    script: str                 # extra per-call steps (may be empty)
    facts: str                  # the only facts the agent may state
    contact_id: str = ""        # GHL contact id, or Cora's phone-shaped id ("+1...") which is looked up by exact phone
    phone: str = ""             # optional exact phone; must match the contact when a GHL id is also given
    campaign_name: str = ""


@dataclass
class HandoffResult:
    # shadow | refused | not_dialable | in_progress | already_handed | handed_to_ghl | failed
    status: str
    reference: str = ""
    contact_id: str = ""
    reasons: list[str] = field(default_factory=list)     # short stable codes; never a phone, email or name
    verified_written: bool | None = None


# ── Pure helpers ───────────────────────────────────────────────────────────────

def new_reference(now: datetime | None = None) -> str:
    """Unique code appended to the facts so the field value changes on every handoff (that change starts the GHL
    workflow). Format is recognised by the GHL agent's prompt ("SVC-..."): do not change it without changing the prompt."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d%H%M%S")
    return f"SVC-{stamp}-{secrets.token_hex(3)}"


def facts_with_reference(facts: str, reference: str) -> str:
    return f"{facts.rstrip()}\n\n(Internal reference, never read aloud: {reference})"


def normalize_phone(raw: str, default_country_code: str = "1") -> str | None:
    """E.164 or None. Accepts '+1 (959) 202-2210', '959-202-2210', '19592022210'."""
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return None
    if (raw or "").strip().startswith("+"):
        return f"+{digits}" if 10 <= len(digits) <= 15 else None
    if len(digits) == 10:
        return f"+{default_country_code}{digits}"
    if len(digits) == 11 and digits.startswith(default_country_code):
        return f"+{digits}"
    return None


def _same_number(a: str, b: str) -> bool:
    da, db = re.sub(r"\D", "", a or ""), re.sub(r"\D", "", b or "")
    return bool(da and db) and da[-10:] == db[-10:]


def request_problems(req: HandoffRequest, max_chars: int = MAX_FIELD_CHARS) -> list[str]:
    out: list[str] = []
    if not req.job_id.strip():
        out.append("job_id_required")
    for name in ("purpose", "organization", "facts"):
        if not getattr(req, name).strip():
            out.append(f"{name}_required")
    if not (req.contact_id.strip() or req.phone.strip()):
        out.append("contact_or_phone_required")
    for name in ("purpose", "organization", "script", "facts"):
        if len(getattr(req, name)) > max_chars:
            out.append(f"{name}_too_long")
    return out


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _contact_of(result: Any) -> dict:
    """GHL returns {"contact": {...}} for a single contact; accept the bare record too."""
    if isinstance(result, dict):
        inner = result.get("contact")
        return inner if isinstance(inner, dict) else result
    return {}


def _field_ids(location_fields: list[dict]) -> dict[str, str]:
    """Map our four roles to GHL custom field ids, matching the field name or key (or the key's last segment)."""
    ids: dict[str, str] = {}
    for role, label in FIELD_NAMES.items():
        for f in location_fields:
            key = str(f.get("fieldKey", ""))
            if label in (f.get("name"), key, key.split(".")[-1]) and f.get("id"):
                ids[role] = str(f["id"])
                break
    return ids


def _error_code(exc: Exception) -> str:
    """Short code only. The exception text can carry a response body (which may hold a phone), so it is never stored."""
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__}:{status}" if status else type(exc).__name__


# ── The handoff ────────────────────────────────────────────────────────────────

def hand_off_call(
    session: Session,
    client: Any,
    flags: Any,
    req: HandoffRequest,
    *,
    now: datetime | None = None,
    max_chars: int = MAX_FIELD_CHARS,
    callable_regions: frozenset[str] | None = None,
) -> HandoffResult:
    """
    Write the four fields for one dial job, at most once. Commits the session at the claim and after the write (the claim
    must be visible to other workers BEFORE the GHL write). `client` is an app.adapters.ghl.GHLClient; `flags` is the
    result of get_mode_flags (needs shadow_mode_enabled and ghl_writes_enabled). `callable_regions`: the countries GHL
    may call (default US only); a number outside them, or an invalid one, returns 'not_dialable' and writes nothing.
    """
    now = now or datetime.now(timezone.utc)

    bad = request_problems(req, max_chars)
    if bad:
        return HandoffResult("refused", reasons=bad)

    # Second lock (the first is the dial job's own shadow check): the write is the call.
    if getattr(flags, "shadow_mode_enabled", True) or not getattr(flags, "ghl_writes_enabled", False):
        logger.info("shared voice handoff SHADOW: no GHL write | job_id=%s", req.job_id)
        return HandoffResult("shadow", reasons=["shadow"])

    existing = session.scalars(
        select(SharedVoiceHandoff).where(SharedVoiceHandoff.job_id == req.job_id)
    ).first()

    try:
        if existing is not None:
            return _resume(session, client, req, existing, now, max_chars)
        return _fresh(session, client, req, now, max_chars,
                      callable_regions if callable_regions is not None else parse_allowed(None))
    except (GHLError, ValueError) as exc:
        session.rollback()
        logger.warning("shared voice handoff error | job_id=%s code=%s", req.job_id, _error_code(exc))
        return HandoffResult("failed", reasons=[_error_code(exc)])


def _fresh(session: Session, client: Any, req: HandoffRequest, now: datetime, max_chars: int,
           callable_regions: frozenset[str]) -> HandoffResult:
    contact_id, problems = resolve_ghl_contact(client, req, callable_regions)
    if problems and is_not_dialable(problems):
        # GHL would refuse this call before dialing and leave no trace Cora can read: never hand it over.
        return HandoffResult(STATUS_NOT_DIALABLE, contact_id=contact_id, reasons=problems)
    if problems:
        return HandoffResult("refused", reasons=problems)

    row = SharedVoiceHandoff(
        id=str(uuid.uuid4()), job_id=req.job_id, reference=new_reference(now), contact_id=contact_id,
        campaign_name=(req.campaign_name or None), status=STATUS_PENDING,
    )
    session.add(row)
    try:
        session.commit()          # claim is visible to every other worker BEFORE the GHL write
    except IntegrityError:
        session.rollback()
        logger.info("shared voice handoff: lost the claim, another worker has this job | job_id=%s", req.job_id)
        return HandoffResult("in_progress", reasons=["claimed_by_another_worker"])
    return _write(session, client, req, row, now)


def _resume(session: Session, client: Any, req: HandoffRequest, row: SharedVoiceHandoff, now: datetime,
            max_chars: int) -> HandoffResult:
    """A row for this job already exists: never write blindly a second time."""
    if row.status == STATUS_HANDED:
        # Replay: nothing is written again. Only make sure the after-call reader exists (a crash between the handoff and
        # its reader would otherwise lose the call's result). Idempotent.
        from app.services.shared_voice_ingest import ensure_ingest_job

        if ensure_ingest_job(session, row, now):
            session.commit()
        return HandoffResult("already_handed", row.reference, row.contact_id, verified_written=row.verified_written)

    if row.status == STATUS_PENDING:
        created = _aware(row.created_at) or now
        if now - created < timedelta(seconds=PENDING_GRACE_SECONDS):
            return HandoffResult("in_progress", row.reference, row.contact_id, ["claimed_by_another_worker"])

    # 'pending' that went stale (a worker may have died mid-write) or 'failed': find out whether the write landed.
    ids = _field_ids(client.get_location_fields())
    if "facts" not in ids:
        return _fail(session, row, "custom_fields_missing")
    if _reference_landed(client, row.contact_id, ids["facts"], row.reference):
        row.status, row.verified_written, row.error = STATUS_HANDED, True, None
        row.written_at = row.written_at or now
        from app.services.shared_voice_ingest import ensure_ingest_job

        ensure_ingest_job(session, row, now)
        session.commit()
        logger.info("shared voice handoff: reconciled, the write had landed | job_id=%s", req.job_id)
        return HandoffResult("already_handed", row.reference, row.contact_id, verified_written=True)
    return _write(session, client, req, row, now)      # not there: safe to write, with the SAME reference


def _write(session: Session, client: Any, req: HandoffRequest, row: SharedVoiceHandoff, now: datetime) -> HandoffResult:
    try:
        ids = _field_ids(client.get_location_fields())
        missing = [FIELD_NAMES[r] for r in FIELD_ORDER if r not in ids]
        if missing:
            return _fail(session, row, "custom_fields_missing")

        values = {
            "purpose": req.purpose, "organization": req.organization, "script": req.script,
            "facts": facts_with_reference(req.facts, row.reference),
        }
        # dict order = order sent: purpose, organization, script, then facts LAST (its change starts the workflow)
        client.update_contact_fields(row.contact_id, {ids[r]: values[r] for r in FIELD_ORDER}, mode_flags=_LIVE)
        verified = _read_back(client, row.contact_id, ids["facts"], values["facts"])
    except (GHLError, ValueError) as exc:
        return _fail(session, row, _error_code(exc))

    row.status = STATUS_HANDED
    row.verified_written = verified
    row.error = None if verified else "readback_mismatch"
    row.written_at = now
    # Same transaction as "handed off": a handed-off call always has a reader coming for its result (spec/57 C6).
    from app.services.shared_voice_ingest import ensure_ingest_job

    ensure_ingest_job(session, row, now)
    session.commit()
    if not verified:
        # Escalation trigger (spec/57 section 4): the call may still go out. The caller must alert.
        logger.error("shared voice handoff: read-back did not match | job_id=%s", req.job_id)
    return HandoffResult(
        STATUS_HANDED, row.reference, row.contact_id,
        reasons=[] if verified else ["readback_mismatch"], verified_written=verified,
    )


def _fail(session: Session, row: SharedVoiceHandoff, code: str) -> HandoffResult:
    row.status, row.error = STATUS_FAILED, code[:200]
    session.commit()
    return HandoffResult(STATUS_FAILED, row.reference, row.contact_id, [code])


class _LiveFlags:
    """update_contact_fields wants mode_flags; by this point the caller has already proven both locks are open."""
    ghl_writes_enabled = True


_LIVE = _LiveFlags()


def resolve_ghl_contact(client: Any, req: HandoffRequest,
                        callable_regions: frozenset[str] | None = None) -> tuple[str, list[str]]:
    """The GHL contact id this request means, verified to be reachable. Nothing is created in GHL.

    With `callable_regions`, the number GHL would dial (the one on the contact) must also be one GHL can call: a valid
    number in one of those regions. Otherwise the only problem returned is phone_region's code (spec/57, 2026-12-04)."""
    cid = req.contact_id.strip()
    phone_raw = req.phone.strip() or (cid if cid.startswith("+") else "")
    phone = normalize_phone(phone_raw) if phone_raw else None
    if phone_raw and phone is None:
        return "", ["lookup_phone_invalid"]

    if cid and not cid.startswith("+"):
        contact_id = cid
    else:
        hit = client.find_contact_exact(phone=phone) if phone else None
        if not hit or not hit.get("id"):
            return "", ["contact_not_found_by_phone"]
        contact_id = str(hit["id"])

    contact = _contact_of(client.get_contact(contact_id))
    on_file = str(contact.get("phone") or "")
    if not re.sub(r"\D", "", on_file):
        return "", ["no_phone_number"]
    if phone and not _same_number(phone, on_file):
        return "", ["phone_mismatch"]
    if callable_regions is not None:
        why = not_dialable_reason(normalize_phone(on_file) or on_file, callable_regions)
        if why:
            return contact_id, [why]
    return contact_id, []


def _facts_value(client: Any, contact_id: str, facts_field_id: str) -> str | None:
    contact = _contact_of(client.get_contact(contact_id))
    for f in contact.get("customFields") or []:
        if f.get("id") == facts_field_id:
            return str(f.get("value", ""))
    return None


def _read_back(client: Any, contact_id: str, facts_field_id: str, expected: str) -> bool:
    """A 200 from the write does not prove the value landed whole (it can be cut short)."""
    return _facts_value(client, contact_id, facts_field_id) == expected


def _reference_landed(client: Any, contact_id: str, facts_field_id: str, reference: str) -> bool:
    value = _facts_value(client, contact_id, facts_field_id)
    return value is not None and reference in value
