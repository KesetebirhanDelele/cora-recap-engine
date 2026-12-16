"""
FastAPI dependencies — reusable dependency injection components.

Dashboard auth (spec/58, email sign-in links):
  get_principal()            — who is calling: the master SECRET_KEY (operator "admin", for scripts) or a browser session
                               created from an emailed sign-in link, read from 'Authorization: Bearer <token>' or the
                               cora_session cookie.
  require_dashboard_access() — router-level check on every /dashboard request: signed in, and for viewers only the
                               read-only allow-list (app/api/access.py).
  require_dashboard_auth()   — operator-only actions. Returns {"operator_id": <person's name>}; X-Operator-Id is honoured
                               only for the master key.

Usage in routes:
  @router.post("/{id}/retry-now")
  def retry_now(exception_id: str, auth: DashboardAuth):
      operator_id = auth["operator_id"]
"""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, Header, HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

from app.api import access
from app.config import get_settings

logger = logging.getLogger(__name__)


def _forbidden(message: str, code: int = status.HTTP_403_FORBIDDEN) -> HTTPException:
    return HTTPException(
        status_code=code,
        detail={"error": {"code": "forbidden" if code == 403 else "unauthorized", "message": message, "retryable": False}},
    )


def auth_session_factory():
    """Session factory for sign-in lookups (overridden in tests). A database session is opened only when a session
    token must be looked up; the master key and missing tokens never touch the database."""
    from app.db import get_sync_session

    return get_sync_session


def get_principal(
    connection: HTTPConnection,
    authorization: Annotated[str | None, Header()] = None,
    session_factory=Depends(auth_session_factory),
) -> access.Principal | None:
    token = access.token_from(authorization, connection.cookies.get(access.COOKIE_NAME))
    if not token:
        return None
    master = access.master_principal(token, get_settings().secret_key)
    if master is not None:
        return master
    from app.services.dashboard_access import principal_for_session

    try:
        with session_factory() as session:
            principal = principal_for_session(session, token)
            session.commit()  # last_seen_at
            return principal
    except Exception as exc:
        # table missing (before the migration) or database unreachable: the session cannot be checked, so it is not valid
        logger.warning("dashboard auth: session lookup failed: %s", type(exc).__name__)
        return None


Principal = Annotated[access.Principal | None, Depends(get_principal)]


def require_dashboard_access(connection: HTTPConnection, principal: Principal) -> access.Principal:
    """Every /dashboard request: signed in, and viewers only on the allow-list."""
    is_ws = connection.scope.get("type") == "websocket"
    if principal is None:
        if is_ws:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
        raise _forbidden("Sign in to the dashboard", status.HTTP_401_UNAUTHORIZED)
    method = connection.scope.get("method", "GET")
    if not access.allowed(principal, method, connection.url.path, websocket=is_ws):
        if is_ws:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
        raise _forbidden("Your dashboard login is read-only")
    return principal


def require_dashboard_auth(
    principal: Principal,
    x_operator_id: Annotated[str | None, Header()] = None,
) -> dict:
    """Operator-only actions. Raises 403 when not signed in or for a viewer."""
    if principal is None:
        raise _forbidden("Valid Authorization: Bearer <token> header required")
    if principal.role != access.OPERATOR:
        raise _forbidden("Your dashboard login is read-only")
    name = (x_operator_id or access.MASTER_NAME) if principal.is_master else principal.name
    return {"operator_id": name, "role": principal.role, "is_master": principal.is_master}


DashboardAuth = Annotated[dict, Depends(require_dashboard_auth)]
