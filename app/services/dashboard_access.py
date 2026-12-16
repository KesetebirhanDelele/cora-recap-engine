"""
Dashboard access (spec/58): the allowed-people list, emailed sign-in links and browser sessions.

Flow:
  1. request_link(email)   - when the email is on the list (and not removed, and under the hourly limit) a single-use
                             link token is created; the caller emails it. Unknown emails get the same "ok" answer.
  2. redeem_link(token)    - the link token is marked used and a 30-day session token is returned (the browser cookie).
  3. principal_for_session - every request: session valid, not ended, person still on the list. The role is read from
                             the person's row, so a role change or removal takes effect on the next request.
  4. end_session(token)    - sign out.

Only SHA-256 hashes of tokens are stored. Times are UTC.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import access
from app.models.dashboard_user import DashboardLoginToken, DashboardUser

logger = logging.getLogger(__name__)

LINK = "link"
SESSION = "session"


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _user_by_email(session: Session, email: str) -> DashboardUser | None:
    return session.execute(select(DashboardUser).where(DashboardUser.email == email)).scalar_one_or_none()


def _user_dict(u: DashboardUser) -> dict[str, Any]:
    return {
        "id": u.id, "email": u.email, "name": u.name, "role": u.role,
        "active": u.removed_at is None,
        "created_at": u.created_at, "created_by": u.created_by,
        "updated_at": u.updated_at, "updated_by": u.updated_by,
        "removed_at": u.removed_at, "removed_by": u.removed_by,
        "last_seen_at": u.last_seen_at,
    }


def _end_sessions(session: Session, user_id: str, now: datetime) -> None:
    rows = session.execute(
        select(DashboardLoginToken).where(DashboardLoginToken.user_id == user_id, DashboardLoginToken.used_at.is_(None))
    ).scalars().all()
    for t in rows:
        t.used_at = now


# ── People ────────────────────────────────────────────────────────────────────

def list_users(session: Session) -> list[dict[str, Any]]:
    rows = session.execute(select(DashboardUser).order_by(DashboardUser.removed_at.isnot(None), DashboardUser.name)).scalars().all()
    return [_user_dict(u) for u in rows]


def add_user(session: Session, email: str, name: str, role: str, by: str, now: datetime | None = None) -> dict[str, Any]:
    """Add a person, or bring back a removed one (with the new name and role). Raises ValueError on bad input or when
    the email is already active."""
    e = access.normalize_email(email)
    if e is None:
        raise ValueError("Enter a valid email address")
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("Enter a name (up to 80 characters)")
    if role not in access.ROLES:
        raise ValueError("Role must be viewer or operator")
    now = _now(now)
    u = _user_by_email(session, e)
    if u is not None and u.removed_at is None:
        raise ValueError(f"{e} already has access")
    if u is None:
        u = DashboardUser(id=str(uuid.uuid4()), email=e, name=name, role=role, created_at=now, created_by=by)
        session.add(u)
    else:
        u.name, u.role = name, role
        u.removed_at = u.removed_by = None
        u.updated_at, u.updated_by = now, by
    session.flush()
    return _user_dict(u)


def set_role(session: Session, user_id: str, role: str, by: access.Principal, now: datetime | None = None) -> dict[str, Any]:
    if role not in access.ROLES:
        raise ValueError("Role must be viewer or operator")
    u = session.get(DashboardUser, user_id)
    if u is None or u.removed_at is not None:
        raise LookupError("No such person")
    if by.user_id == u.id and role != access.OPERATOR:
        raise ValueError("You cannot take operator access away from yourself")
    u.role = role
    u.updated_at, u.updated_by = _now(now), by.name
    session.flush()
    return _user_dict(u)


def remove_user(session: Session, user_id: str, by: access.Principal, now: datetime | None = None) -> dict[str, Any]:
    """Remove access: the person is signed out everywhere and unused links stop working."""
    u = session.get(DashboardUser, user_id)
    if u is None or u.removed_at is not None:
        raise LookupError("No such person")
    if by.user_id == u.id:
        raise ValueError("You cannot remove yourself")
    now = _now(now)
    u.removed_at, u.removed_by = now, by.name
    _end_sessions(session, u.id, now)
    session.flush()
    return _user_dict(u)


def remove_by_email(session: Session, email: str, by: str, now: datetime | None = None) -> bool:
    """CLI helper (no self-check: the server CLI acts as the master)."""
    e = access.normalize_email(email)
    u = _user_by_email(session, e) if e else None
    if u is None or u.removed_at is not None:
        return False
    now = _now(now)
    u.removed_at, u.removed_by = now, by
    _end_sessions(session, u.id, now)
    session.flush()
    return True


# ── Sign-in links and sessions ────────────────────────────────────────────────

def request_link(session: Session, email: str, now: datetime | None = None) -> tuple[dict[str, Any], str] | None:
    """(person, link token) when a link should be emailed, else None. Never says why (unknown email or rate limit)."""
    e = access.normalize_email(email)
    if e is None:
        return None
    u = _user_by_email(session, e)
    if u is None or u.removed_at is not None:
        return None
    now = _now(now)
    recent = session.execute(
        select(func.count()).select_from(DashboardLoginToken).where(
            DashboardLoginToken.user_id == u.id,
            DashboardLoginToken.kind == LINK,
            DashboardLoginToken.created_at > now - timedelta(hours=1),
        )
    ).scalar_one()
    if recent >= access.LINK_REQUESTS_PER_HOUR:
        logger.warning("dashboard_access: link limit reached for user %s", u.id)
        return None
    token = access.new_token()
    session.add(DashboardLoginToken(
        id=str(uuid.uuid4()), user_id=u.id, kind=LINK, token_hash=access.hash_token(token),
        created_at=now, expires_at=now + access.LINK_TTL,
    ))
    session.flush()
    return _user_dict(u), token


def redeem_link(session: Session, token: str, now: datetime | None = None) -> tuple[str, access.Principal] | None:
    """Swap a valid, unused link token for a new session token. None when the link is unknown, used, expired, or the
    person was removed."""
    if not token:
        return None
    now = _now(now)
    t = session.execute(
        select(DashboardLoginToken).where(
            DashboardLoginToken.token_hash == access.hash_token(token), DashboardLoginToken.kind == LINK,
        )
    ).scalar_one_or_none()
    if t is None or t.used_at is not None or access.as_utc(t.expires_at) <= now:
        return None
    u = session.get(DashboardUser, t.user_id)
    t.used_at = now
    if u is None or u.removed_at is not None or u.role not in access.ROLES:
        session.flush()
        return None
    session_token = access.new_token()
    session.add(DashboardLoginToken(
        id=str(uuid.uuid4()), user_id=u.id, kind=SESSION, token_hash=access.hash_token(session_token),
        created_at=now, expires_at=now + access.SESSION_TTL,
    ))
    u.last_seen_at = now
    session.flush()
    return session_token, access.Principal(u.name, u.role, email=u.email, user_id=u.id)


def principal_for_session(session: Session, token: str, now: datetime | None = None) -> access.Principal | None:
    now = _now(now)
    t = session.execute(
        select(DashboardLoginToken).where(
            DashboardLoginToken.token_hash == access.hash_token(token), DashboardLoginToken.kind == SESSION,
        )
    ).scalar_one_or_none()
    if t is None or t.used_at is not None or access.as_utc(t.expires_at) <= now:
        return None
    u = session.get(DashboardUser, t.user_id)
    if u is None or u.removed_at is not None or u.role not in access.ROLES:
        return None
    seen = access.as_utc(u.last_seen_at)
    if seen is None or now - seen >= access.LAST_SEEN_EVERY:
        u.last_seen_at = now
    return access.Principal(u.name, u.role, email=u.email, user_id=u.id)


def end_session(session: Session, token: str, now: datetime | None = None) -> bool:
    t = session.execute(
        select(DashboardLoginToken).where(
            DashboardLoginToken.token_hash == access.hash_token(token), DashboardLoginToken.kind == SESSION,
        )
    ).scalar_one_or_none()
    if t is None or t.used_at is not None:
        return False
    t.used_at = _now(now)
    session.flush()
    return True


# ── Email ─────────────────────────────────────────────────────────────────────

def login_link_url(frontend_url: str, token: str) -> str:
    return f"{frontend_url.rstrip('/')}/login/verify?token={token}"


def send_login_email(settings: Any, email: str, name: str, url: str) -> None:
    """Email the sign-in link. Non-fatal: a failure is logged without the link."""
    from app.services.alerting import _smtp_send

    minutes = int(access.LINK_TTL.total_seconds() // 60)
    body = (
        f"Hi {name},\n\n"
        f"Use this link to sign in to the Cora dashboard. It works once and expires in {minutes} minutes:\n\n"
        f"{url}\n\n"
        "If you did not ask to sign in, ignore this email.\n"
    )
    _smtp_send(settings, [email], "Your Cora dashboard sign-in link", body, log_label="dashboard_login")
