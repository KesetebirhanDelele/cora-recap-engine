"""
Dashboard sign-in and access management (spec/58).

public_router (no sign-in needed):
  POST /dashboard/auth/request-link  {email}  -> always {"ok": true}; emails a link only to allowed people
  POST /dashboard/auth/redeem        {token}  -> {"session_token", "name", "role"} or 401 (used, expired or unknown link)
  POST /dashboard/auth/logout                 -> ends the caller's session (Bearer token or cookie)

access_router (operators only; the Settings "Dashboard access" section):
  GET  /dashboard/access/users
  POST /dashboard/access/users                 {email, name, role}
  POST /dashboard/access/users/{id}/role       {role}
  POST /dashboard/access/users/{id}/remove
"""
from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel

from app.api import access
from app.api.deps import DashboardAuth, auth_session_factory, require_dashboard_access
from app.config import get_settings
from app.services import dashboard_access as svc

logger = logging.getLogger(__name__)

public_router = APIRouter(prefix="/dashboard/auth", tags=["dashboard-auth"])
access_router = APIRouter(prefix="/dashboard/access", tags=["dashboard-access"],
                          dependencies=[Depends(require_dashboard_access)])


def _error(code: int, kind: str, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"error": {"code": kind, "message": message, "retryable": False}})


class LinkRequest(BaseModel):
    email: str


class RedeemRequest(BaseModel):
    token: str


class AddUserRequest(BaseModel):
    email: str
    name: str
    role: str


class RoleRequest(BaseModel):
    role: str


# ── Sign-in (public) ──────────────────────────────────────────────────────────

@public_router.post("/request-link")
def request_link(body: LinkRequest, background: BackgroundTasks, session_factory=Depends(auth_session_factory)) -> dict:
    """Same answer whether or not the email is allowed, so the list cannot be probed. The email goes out after the
    response so timing does not give it away either."""
    try:
        with session_factory() as session:
            hit = svc.request_link(session, body.email)
            session.commit()
    except Exception as exc:
        logger.warning("dashboard auth: link request failed: %s", type(exc).__name__)
        hit = None
    if hit is not None:
        user, token = hit
        settings = get_settings()
        background.add_task(svc.send_login_email, settings, user["email"], user["name"],
                            svc.login_link_url(settings.frontend_url, token))
        logger.info("dashboard auth: sign-in link issued for user %s", user["id"])
    return {"ok": True}


@public_router.post("/redeem")
def redeem(body: RedeemRequest, session_factory=Depends(auth_session_factory)) -> dict:
    with session_factory() as session:
        result = svc.redeem_link(session, body.token)
        session.commit()
    if result is None:
        raise _error(status.HTTP_401_UNAUTHORIZED, "link_invalid",
                     "This sign-in link has expired or was already used. Ask for a new one.")
    session_token, principal = result
    logger.info("dashboard auth: signed in user %s", principal.user_id)
    return {"session_token": session_token, "name": principal.name, "role": principal.role,
            "max_age_seconds": int(access.SESSION_TTL.total_seconds())}


@public_router.post("/logout")
def logout(request: Request, authorization: Annotated[str | None, Header()] = None,
           session_factory=Depends(auth_session_factory)) -> dict:
    token = access.token_from(authorization, request.cookies.get(access.COOKIE_NAME))
    if token and access.master_principal(token, get_settings().secret_key) is None:
        with session_factory() as session:
            svc.end_session(session, token)
            session.commit()
    return {"ok": True}


# ── Access management (operators) ─────────────────────────────────────────────

@access_router.get("/users")
def list_people(auth: DashboardAuth, session_factory=Depends(auth_session_factory)) -> dict[str, Any]:
    with session_factory() as session:
        return {"users": svc.list_users(session)}


@access_router.post("/users")
def add_person(body: AddUserRequest, auth: DashboardAuth, session_factory=Depends(auth_session_factory)) -> dict:
    try:
        with session_factory() as session:
            user = svc.add_user(session, body.email, body.name, body.role, by=auth["operator_id"])
            session.commit()
    except ValueError as exc:
        raise _error(status.HTTP_400_BAD_REQUEST, "invalid", str(exc)) from exc
    logger.info("dashboard access: %s added user %s as %s", auth["operator_id"], user["id"], user["role"])
    return {"user": user}


@access_router.post("/users/{user_id}/role")
def change_role(user_id: str, body: RoleRequest, auth: DashboardAuth,
                principal=Depends(require_dashboard_access), session_factory=Depends(auth_session_factory)) -> dict:
    by = access.Principal(auth["operator_id"], principal.role, principal.is_master, principal.email, principal.user_id)
    try:
        with session_factory() as session:
            user = svc.set_role(session, user_id, body.role, by=by)
            session.commit()
    except LookupError as exc:
        raise _error(status.HTTP_404_NOT_FOUND, "not_found", str(exc)) from exc
    except ValueError as exc:
        raise _error(status.HTTP_400_BAD_REQUEST, "invalid", str(exc)) from exc
    logger.info("dashboard access: %s set user %s to %s", auth["operator_id"], user_id, body.role)
    return {"user": user}


@access_router.post("/users/{user_id}/remove")
def remove_person(user_id: str, auth: DashboardAuth,
                  principal=Depends(require_dashboard_access), session_factory=Depends(auth_session_factory)) -> dict:
    by = access.Principal(auth["operator_id"], principal.role, principal.is_master, principal.email, principal.user_id)
    try:
        with session_factory() as session:
            user = svc.remove_user(session, user_id, by=by)
            session.commit()
    except LookupError as exc:
        raise _error(status.HTTP_404_NOT_FOUND, "not_found", str(exc)) from exc
    except ValueError as exc:
        raise _error(status.HTTP_400_BAD_REQUEST, "invalid", str(exc)) from exc
    logger.info("dashboard access: %s removed user %s", auth["operator_id"], user_id)
    return {"user": user}
