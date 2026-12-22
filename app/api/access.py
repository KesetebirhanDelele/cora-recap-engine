"""
Dashboard access rules (spec/58). Pure logic only: roles, token helpers, email checks and the viewer allow-list.
Database work (people, sign-in links, sessions) lives in app/services/dashboard_access.py.

Roles:
  operator - everything (the master SECRET_KEY, used by scripts, is the operator "admin").
  viewer   - GET requests on VIEWER_GET_PATHS only. Deny by default: a new endpoint is operator-only until listed here.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

OPERATOR = "operator"
VIEWER = "viewer"
ROLES = (OPERATOR, VIEWER)
MASTER_NAME = "admin"
COOKIE_NAME = "cora_session"
LAST_SEEN_EVERY = timedelta(minutes=5)
LINK_TTL = timedelta(minutes=15)  # an emailed sign-in link works once, within 15 minutes
SESSION_TTL = timedelta(days=30)  # then the person asks for a new link
LINK_REQUESTS_PER_HOUR = 5  # per person; more requests in the hour are ignored silently

# Paths under /dashboard a viewer may GET (the Analytics section, Kes 2026-12-16). "{id}" matches one path segment.
VIEWER_GET_PATHS: tuple[str, ...] = (
    "/dashboard/auth/me",
    "/dashboard/health",
    "/dashboard/card-metrics",
    "/dashboard/voice-performance",
    "/dashboard/voice-performance/earliest-date",
    "/dashboard/metrics",
    "/dashboard/ai-timeseries",
    "/dashboard/intent-calls",
    "/dashboard/recent-calls",
    "/dashboard/campaign-overview",
    "/dashboard/lead/{id}/detail",
    "/dashboard/lead/{id}/trace",
    "/dashboard/staff-call-quality",
    "/dashboard/tag-ai-cold-leads/runs",
    "/dashboard/explorer-queue",
    "/dashboard/callback-followups",
    "/dashboard/signup-intake",
    "/dashboard/admissions-report",                    # spec/59 (Taiwo)
    "/dashboard/admissions-report/calls.csv",
    "/dashboard/admissions-report/appointments.csv",
    "/dashboard/explorer-insights",                    # spec/60 (Ali)
    "/dashboard/explorer-insights/calls.csv",
    "/dashboard/explorer-insights/people.csv",
)
_VIEWER_RE = tuple(re.compile("^" + re.escape(p).replace(r"\{id\}", "[^/]+") + "/?$") for p in VIEWER_GET_PATHS)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    is_master: bool = False
    email: str | None = None
    user_id: str | None = None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    """A fresh random token (about 256 bits)."""
    return secrets.token_urlsafe(32)


def token_from(authorization: str | None, cookie: str | None) -> str | None:
    """The token from 'Authorization: Bearer <token>' or the session cookie (header wins)."""
    if authorization and authorization.startswith("Bearer "):
        tok = authorization[len("Bearer "):].strip()
        if tok:
            return tok
    return (cookie or "").strip() or None


def normalize_email(email: str | None) -> str | None:
    """Lower-cased, trimmed email, or None when it does not look like an email address."""
    e = (email or "").strip().lower()
    if len(e) > 254 or not _EMAIL_RE.match(e):
        return None
    return e


def master_principal(token: str | None, master_key: str | None) -> Principal | None:
    """The operator "admin" when the token is the master SECRET_KEY (constant-time compare; 'changeme' never counts)."""
    if not token or not master_key or master_key == "changeme":
        return None
    if hmac.compare_digest(token.encode(), master_key.encode()):
        return Principal(MASTER_NAME, OPERATOR, is_master=True)
    return None


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; treat them as UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def viewer_may(method: str, path: str) -> bool:
    """True when a viewer may make this request."""
    if method.upper() not in ("GET", "HEAD"):
        return False
    return any(r.match(path) for r in _VIEWER_RE)


def allowed(principal: Principal, method: str, path: str, websocket: bool = False) -> bool:
    if principal.role == OPERATOR:
        return True
    if websocket:
        return False
    return viewer_may(method, path)
