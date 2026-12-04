"""
What a lead's "not interested" / "wrong number" still forbids, and for how long (spec/36, "cool-off").

Rule (Kes, 2026-12-04): "not interested" ends the current campaign cycle - every queued call, text and email goes - and
the person may be contacted again only after a cool-off (60 days, app_config `not_interested_cooloff_days`). A wrong
number never comes back. A "not interested" / "wrong number" reply still waiting for a person to review it holds calls
and sends until someone decides.

Cora files its leads under the phone number while GHL replies arrive under the GHL contact id, so everything here
matches on both.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.core import optout as oo

logger = logging.getLogger(__name__)

DEFAULT_COOLOFF_DAYS = 60
_PHONE_SHAPE = re.compile(r"^\+?[\d\s().-]{10,}$")


@dataclass(frozen=True)
class Hold:
    kind: str                  # not_interested | wrong_number | review
    reason: str

    @property
    def skip_reason(self) -> str:
        return "reply_awaiting_review" if self.kind == "review" else self.kind


def phone_key(value: str | None) -> str:
    """E.164 form of a phone-shaped value, '' for anything else (a GHL contact id is not a phone)."""
    v = (value or "").strip()
    if not _PHONE_SHAPE.match(v):
        return ""
    digits = re.sub(r"\D", "", v)
    if len(digits) < 10:
        return ""
    return "+1" + digits if len(digits) == 10 else "+" + digits


def _keys(*values: str | None) -> list[str]:
    out: set[str] = set()
    for v in values:
        if v:
            out.add(v)
            if phone_key(v):
                out.add(phone_key(v))
    return sorted(out)


def lead_rows(session: Session, *values: str | None) -> list[tuple[str, str | None, bool]]:
    """(contact_id, normalized_phone, invalid) of every Cora lead matching any of the ids / phone numbers."""
    keys = _keys(*values)
    if not keys:
        return []
    q = text("SELECT contact_id, normalized_phone, invalid FROM lead_state "
             "WHERE contact_id IN :k OR normalized_phone IN :k ORDER BY contact_id").bindparams(bindparam("k", expanding=True))
    return [(r[0], r[1], bool(r[2])) for r in session.execute(q, {"k": keys}).fetchall()]


def cooloff_days(session: Session, settings: Any = None) -> int:
    from app.core.app_config import get_str

    try:
        if settings is None:
            from app.config import get_settings

            settings = get_settings()
        return max(0, int(str(get_str("not_interested_cooloff_days", session, settings, str(DEFAULT_COOLOFF_DAYS))).strip()))
    except Exception:
        return DEFAULT_COOLOFF_DAYS


def cutoff(session: Session, settings: Any = None) -> datetime:
    return datetime.now(tz=timezone.utc) - timedelta(days=cooloff_days(session, settings))


def _all_keys(session: Session, contact_id: str, phone: str | None) -> tuple[list[str], list[tuple]]:
    rows = lead_rows(session, contact_id, phone)
    return _keys(contact_id, phone, *[r[0] for r in rows], *[r[1] for r in rows]), rows


def _said_on_call(session: Session, keys: list[str], since: datetime, *, older: bool = False) -> bool:
    q = text("SELECT 1 FROM call_events WHERE detected_intent = 'not_interested' AND contact_id IN :k AND created_at "
             + ("<" if older else ">=") + " :since LIMIT 1").bindparams(bindparam("k", expanding=True))
    return session.execute(q, {"k": keys, "since": since}).scalar() == 1


def _reply_rows(session: Session, keys: list[str], since: datetime) -> list[tuple[str, str, bool]]:
    q = text("SELECT kind, status, created_at >= :since FROM optout_actions WHERE (contact_id IN :k OR contact_phone IN :k) "
             "AND kind IN (:ni, :wn) AND status IN ('applied','review')").bindparams(bindparam("k", expanding=True))
    params = {"k": keys, "since": since, "ni": oo.NOT_INTERESTED, "wn": oo.WRONG_NUMBER}
    return [(r[0], r[1], bool(r[2])) for r in session.execute(q, params).fetchall()]


def contact_hold(session: Session, settings: Any, contact_id: str, phone: str | None = "") -> Hold | None:
    """Why this person must not be called or entered into a campaign now, or None. A failed lookup returns None with a
    warning (like the other database guards), inside a savepoint so it never poisons the caller's transaction."""
    try:
        with session.begin_nested():
            keys, rows = _all_keys(session, contact_id, phone)
            if not keys:
                return None
            if any(r[2] for r in rows):
                return Hold(oo.WRONG_NUMBER, "marked wrong number / invalid in Cora")
            since = cutoff(session, settings)
            if _said_on_call(session, keys, since):
                return Hold(oo.NOT_INTERESTED, "said not interested on a call, inside the cool-off")
            replies = _reply_rows(session, keys, since)
        for kind, status, recent in replies:
            if status == "applied" and kind == oo.WRONG_NUMBER:
                return Hold(oo.WRONG_NUMBER, "replied wrong number")
            if status == "applied" and recent:
                return Hold(oo.NOT_INTERESTED, "replied not interested, inside the cool-off")
        if any(status == "review" for _, status, _ in replies):
            return Hold("review", "a not interested / wrong number reply is waiting for review")
    except Exception as exc:
        logger.warning("stop_memory: lookup failed, not holding | contact_id=%s: %s", contact_id, exc)
    return None


def cooled_off(session: Session, settings: Any, contact_id: str, phone: str | None = "") -> bool:
    """True when the only 'not interested' on record is older than the cool-off, so a new campaign entry may reopen the
    lead. Call only after contact_hold() returned None."""
    try:
        with session.begin_nested():
            keys, _ = _all_keys(session, contact_id, phone)
            if not keys:
                return False
            since = cutoff(session, settings)
            if _said_on_call(session, keys, since, older=True):
                return True
            return any(k == oo.NOT_INTERESTED and s == "applied" and not recent for k, s, recent in _reply_rows(session, keys, since))
    except Exception as exc:
        logger.warning("stop_memory: cool-off lookup failed | contact_id=%s: %s", contact_id, exc)
        return False
