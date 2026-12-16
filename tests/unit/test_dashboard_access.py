"""spec/58: dashboard sign-in by emailed link - allowed-people list, links, sessions, viewer allow-list, operator-only
actions, Settings access management and the server CLI. No real email is sent (the sender is patched)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from app.api import access
from app.api.deps import DashboardAuth, auth_session_factory, require_dashboard_access
from app.models.dashboard_user import DashboardLoginToken, DashboardUser
from app.services import dashboard_access as svc

MASTER = "m" * 40
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)
KES = access.Principal("Kes", "operator")


# ── pure rules ────────────────────────────────────────────────────────────────

def test_master_key_is_operator_admin():
    assert access.master_principal(MASTER, MASTER) == access.Principal("admin", "operator", is_master=True)
    assert access.master_principal("other", MASTER) is None
    assert access.master_principal("changeme", "changeme") is None
    assert access.master_principal(None, MASTER) is None


def test_token_header_wins_over_cookie():
    assert access.token_from("Bearer abc", "cookie") == "abc"
    assert access.token_from(None, "cookie") == "cookie"
    assert access.token_from("Basic x", None) is None
    assert access.token_from("Bearer ", "  ") is None


@pytest.mark.parametrize("raw,expected", [
    ("  Taiwo@Colaberry.COM ", "taiwo@colaberry.com"),
    ("a@b.co", "a@b.co"),
    ("not-an-email", None), ("a@b", None), ("a b@c.com", None), ("", None), (None, None),
])
def test_normalize_email(raw, expected):
    assert access.normalize_email(raw) == expected


@pytest.mark.parametrize("method,path,ok", [
    ("GET", "/dashboard/voice-performance", True),
    ("GET", "/dashboard/voice-performance/earliest-date", True),
    ("GET", "/dashboard/lead/abc123/detail", True),
    ("GET", "/dashboard/lead/abc/def/detail", False),
    ("GET", "/dashboard/explorer-queue", True),
    ("HEAD", "/dashboard/health", True),
    ("GET", "/dashboard/settings", False),
    ("GET", "/dashboard/access/users", False),
    ("GET", "/dashboard/db/tables", False),
    ("GET", "/dashboard/mode", False),
    ("GET", "/dashboard/exceptions", False),
    ("GET", "/dashboard/alerts", False),
    ("GET", "/dashboard/optouts", False),
    ("POST", "/dashboard/actions/callback-followup", False),
    ("POST", "/dashboard/voice-performance", False),
    ("GET", "/dashboard/voice-performance-extra", False),
])
def test_viewer_allow_list(method, path, ok):
    assert access.viewer_may(method, path) is ok


def test_operator_may_everything_viewer_never_websocket():
    vw = access.Principal("Taiwo", "viewer")
    assert access.allowed(KES, "POST", "/dashboard/mode") and access.allowed(KES, "GET", "/x", websocket=True)
    assert not access.allowed(vw, "GET", "/dashboard/health", websocket=True)


def test_every_allow_listed_path_is_a_real_dashboard_route():
    """A typo in the allow-list would silently hide a tile from viewers."""
    from app.api.routes.dashboard_v2 import router
    real = {r.path.replace("{contact_id}", "{id}") for r in router.routes if "GET" in getattr(r, "methods", set())}
    assert set(access.VIEWER_GET_PATHS) <= real


def test_dashboard_and_access_routers_enforce_sign_in():
    from app.api.routes.dashboard_auth import access_router, public_router
    from app.api.routes.dashboard_v2 import router
    for r in (router, access_router):
        assert any(d.dependency is require_dashboard_access for d in r.dependencies)
    assert not public_router.dependencies


def test_dashboard_app_registers_sign_in_routes():
    from app.api.dashboard_main import create_app
    paths = {r.path for r in create_app().routes}
    assert {"/dashboard/auth/request-link", "/dashboard/auth/redeem", "/dashboard/auth/logout",
            "/dashboard/access/users", "/dashboard/auth/me"} <= paths


# ── service: people, links, sessions ─────────────────────────────────────────

@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    DashboardUser.__table__.create(engine)
    DashboardLoginToken.__table__.create(engine)
    with Session(engine) as s:
        yield s


def _add(db, email="taiwo@example.com", name="Taiwo", role="viewer"):
    u = svc.add_user(db, email, name, role, by="Kes", now=NOW)
    db.commit()
    return u


def _session_for(db, email="taiwo@example.com", now=NOW):
    _, link = svc.request_link(db, email, now=now)
    tok, _ = svc.redeem_link(db, link, now=now)
    db.commit()
    return tok


@pytest.mark.parametrize("email,name,role", [
    ("bad", "Taiwo", "viewer"), ("t@example.com", "", "viewer"), ("t@example.com", "Taiwo", "boss"),
])
def test_add_rejects_bad_input(db, email, name, role):
    with pytest.raises(ValueError):
        svc.add_user(db, email, name, role, by="Kes")


def test_add_lowercases_and_refuses_duplicates_then_reactivates(db):
    u = _add(db, email="Taiwo@Example.com")
    assert u["email"] == "taiwo@example.com" and u["created_by"] == "Kes"
    with pytest.raises(ValueError):
        svc.add_user(db, "taiwo@example.com", "Taiwo", "viewer", by="Kes")
    svc.remove_user(db, u["id"], by=KES, now=NOW)
    back = svc.add_user(db, "taiwo@example.com", "Taiwo D", "operator", by="Kes", now=NOW)
    assert back["id"] == u["id"] and back["active"] and back["role"] == "operator" and back["name"] == "Taiwo D"


def test_link_only_for_allowed_people_and_stores_only_hashes(db):
    _add(db)
    assert svc.request_link(db, "stranger@example.com", now=NOW) is None
    assert svc.request_link(db, "not an email", now=NOW) is None
    user, link = svc.request_link(db, " TAIWO@example.com ", now=NOW)
    row = db.query(DashboardLoginToken).one()
    assert user["name"] == "Taiwo" and row.kind == "link" and row.token_hash == access.hash_token(link)
    assert link not in row.token_hash and len(link) >= 40
    assert access.as_utc(row.expires_at) == NOW + timedelta(minutes=15)


def test_link_is_single_use_and_expires(db):
    _add(db)
    _, link = svc.request_link(db, "taiwo@example.com", now=NOW)
    assert svc.redeem_link(db, link, now=NOW + timedelta(minutes=16)) is None
    _, link2 = svc.request_link(db, "taiwo@example.com", now=NOW)
    tok, p = svc.redeem_link(db, link2, now=NOW + timedelta(minutes=1))
    assert p.name == "Taiwo" and p.role == "viewer" and tok != link2
    assert svc.redeem_link(db, link2, now=NOW + timedelta(minutes=2)) is None


def test_link_request_limit_per_hour(db):
    _add(db)
    for i in range(access.LINK_REQUESTS_PER_HOUR):
        assert svc.request_link(db, "taiwo@example.com", now=NOW + timedelta(minutes=i)) is not None
    assert svc.request_link(db, "taiwo@example.com", now=NOW + timedelta(minutes=10)) is None
    assert svc.request_link(db, "taiwo@example.com", now=NOW + timedelta(minutes=70)) is not None


def test_link_token_is_not_a_session_and_session_is_not_a_link(db):
    _add(db)
    _, link = svc.request_link(db, "taiwo@example.com", now=NOW)
    assert svc.principal_for_session(db, link, now=NOW) is None
    tok, _ = svc.redeem_link(db, link, now=NOW)
    assert svc.redeem_link(db, tok, now=NOW) is None
    assert svc.principal_for_session(db, tok, now=NOW).name == "Taiwo"


def test_session_expires_after_30_days_and_on_sign_out(db):
    _add(db)
    tok = _session_for(db)
    assert svc.principal_for_session(db, tok, now=NOW + timedelta(days=29)) is not None
    assert svc.principal_for_session(db, tok, now=NOW + timedelta(days=31)) is None
    tok2 = _session_for(db)
    assert svc.end_session(db, tok2) and svc.principal_for_session(db, tok2, now=NOW) is None


def test_role_change_and_removal_take_effect_immediately(db):
    u = _add(db)
    tok = _session_for(db)
    svc.set_role(db, u["id"], "operator", by=KES, now=NOW)
    assert svc.principal_for_session(db, tok, now=NOW).role == "operator"
    _, unused_link = svc.request_link(db, "taiwo@example.com", now=NOW)
    removed = svc.remove_user(db, u["id"], by=KES, now=NOW)
    assert removed["removed_by"] == "Kes" and not removed["active"]
    assert svc.principal_for_session(db, tok, now=NOW) is None
    assert svc.redeem_link(db, unused_link, now=NOW) is None
    assert svc.request_link(db, "taiwo@example.com", now=NOW) is None


def test_operator_cannot_remove_or_demote_themself(db):
    me = _add(db, email="kes@example.com", name="Kes", role="operator")
    self_p = access.Principal("Kes", "operator", user_id=me["id"])
    with pytest.raises(ValueError):
        svc.remove_user(db, me["id"], by=self_p)
    with pytest.raises(ValueError):
        svc.set_role(db, me["id"], "viewer", by=self_p)
    with pytest.raises(LookupError):
        svc.remove_user(db, "nope", by=self_p)


def test_last_seen_written_at_most_every_five_minutes(db):
    _add(db)
    tok = _session_for(db)
    svc.principal_for_session(db, tok, now=NOW + timedelta(minutes=2))
    assert access.as_utc(db.query(DashboardUser).one().last_seen_at) == NOW
    svc.principal_for_session(db, tok, now=NOW + timedelta(minutes=6))
    assert access.as_utc(db.query(DashboardUser).one().last_seen_at) == NOW + timedelta(minutes=6)


def test_login_email_contains_link_and_goes_only_to_the_person():
    with patch("app.services.alerting._smtp_send") as send:
        svc.send_login_email(SimpleNamespace(), "taiwo@example.com", "Taiwo", "https://d.example/login/verify?token=T")
    args, kwargs = send.call_args
    assert args[1] == ["taiwo@example.com"] and "token=T" in args[3] and "15 minutes" in args[3]
    assert kwargs["log_label"] == "dashboard_login"


# ── wired into FastAPI ───────────────────────────────────────────────────────

@pytest.fixture
def client(db):
    from app.api.routes.dashboard_auth import access_router, public_router

    r = APIRouter(prefix="/dashboard", dependencies=[Depends(require_dashboard_access)])

    @r.get("/auth/me")
    def me(p=Depends(require_dashboard_access)):
        return {"name": p.name, "role": p.role}

    @r.get("/voice-performance")
    def vp():
        return {"ok": True}

    @r.get("/settings")
    def settings_():
        return {"secret": "x"}

    @r.post("/actions/retry")
    def retry(auth: DashboardAuth):
        return auth

    @r.websocket("/ws/events")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    @contextmanager
    def same_session():
        yield db

    app = FastAPI()
    app.include_router(r)
    app.include_router(public_router)
    app.include_router(access_router)
    app.dependency_overrides[auth_session_factory] = lambda: same_session
    fake = SimpleNamespace(secret_key=MASTER, frontend_url="https://dash.example/")
    sent: list[tuple] = []
    with patch("app.api.deps.get_settings", return_value=fake), \
         patch("app.api.routes.dashboard_auth.get_settings", return_value=fake), \
         patch("app.api.routes.dashboard_auth.svc.send_login_email", side_effect=lambda *a: sent.append(a)):
        c = TestClient(app)
        c.sent = sent
        yield c


def _sign_in(client, db, email="taiwo@example.com", name="Taiwo", role="viewer"):
    """Add the person, request a link, read it from the captured email and redeem it. Returns auth headers."""
    _add(db, email=email, name=name, role=role)
    assert client.post("/dashboard/auth/request-link", json={"email": email}).json() == {"ok": True}
    url = client.sent[-1][3]
    assert url.startswith("https://dash.example/login/verify?token=")
    token = parse_qs(urlparse(url).query)["token"][0]
    r = client.post("/dashboard/auth/redeem", json={"token": token})
    assert r.status_code == 200 and r.json()["role"] == role
    return {"Authorization": f"Bearer {r.json()['session_token']}"}, token


def test_not_signed_in_gets_401(client):
    assert client.get("/dashboard/voice-performance").status_code == 401
    assert client.post("/dashboard/actions/retry").status_code == 401
    assert client.get("/dashboard/access/users").status_code == 401


def test_unknown_email_gets_the_same_answer_and_no_email(client):
    r = client.post("/dashboard/auth/request-link", json={"email": "stranger@example.com"})
    assert r.status_code == 200 and r.json() == {"ok": True} and client.sent == []


def test_used_link_is_refused(client, db):
    _, link = _sign_in(client, db)
    r = client.post("/dashboard/auth/redeem", json={"token": link})
    assert r.status_code == 401 and r.json()["detail"]["error"]["code"] == "link_invalid"


def test_viewer_reads_analytics_but_nothing_else(client, db):
    h, _ = _sign_in(client, db)
    assert client.get("/dashboard/auth/me", headers=h).json() == {"name": "Taiwo", "role": "viewer"}
    assert client.get("/dashboard/voice-performance", headers=h).status_code == 200
    assert client.get("/dashboard/settings", headers=h).status_code == 403
    assert client.post("/dashboard/actions/retry", headers=h).status_code == 403
    assert client.get("/dashboard/access/users", headers=h).status_code == 403
    assert client.post("/dashboard/access/users", headers=h,
                       json={"email": "x@example.com", "name": "X", "role": "operator"}).status_code == 403


def test_session_works_from_the_cookie(client, db):
    h, _ = _sign_in(client, db)
    client.cookies.set(access.COOKIE_NAME, h["Authorization"].split()[1])
    assert client.get("/dashboard/voice-performance").status_code == 200
    assert client.get("/dashboard/settings").status_code == 403


def test_viewer_websocket_refused_operator_accepted(client, db):
    v, _ = _sign_in(client, db)
    o, _ = _sign_in(client, db, email="kes@example.com", name="Kes", role="operator")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/dashboard/ws/events", headers=v) as w:
            w.receive_text()
    with client.websocket_connect("/dashboard/ws/events", headers=o) as w:
        assert w.receive_text() == "hi"


def test_operator_action_records_the_persons_name_not_the_header(client, db):
    h, _ = _sign_in(client, db, email="kes@example.com", name="Kes", role="operator")
    r = client.post("/dashboard/actions/retry", headers={**h, "X-Operator-Id": "someone"})
    assert r.status_code == 200 and r.json()["operator_id"] == "Kes"


def test_master_key_keeps_working_and_honours_operator_header(client):
    h = {"Authorization": f"Bearer {MASTER}"}
    assert client.get("/dashboard/settings", headers=h).status_code == 200
    assert client.post("/dashboard/actions/retry", headers={**h, "X-Operator-Id": "kes"}).json()["operator_id"] == "kes"
    assert client.post("/dashboard/actions/retry", headers=h).json()["operator_id"] == "admin"


def test_sign_out_ends_the_session(client, db):
    h, _ = _sign_in(client, db)
    assert client.post("/dashboard/auth/logout", headers=h).json() == {"ok": True}
    assert client.get("/dashboard/voice-performance", headers=h).status_code == 401


def test_operator_manages_the_allowed_list_in_settings(client, db):
    h, _ = _sign_in(client, db, email="kes@example.com", name="Kes", role="operator")
    r = client.post("/dashboard/access/users", headers=h,
                    json={"email": "Taiwo@Example.com", "name": "Taiwo", "role": "viewer"})
    assert r.status_code == 200 and r.json()["user"]["created_by"] == "Kes"
    tid = r.json()["user"]["id"]
    assert client.post("/dashboard/access/users", headers=h,
                       json={"email": "taiwo@example.com", "name": "T", "role": "viewer"}).status_code == 400
    assert client.post("/dashboard/access/users", headers=h,
                       json={"email": "bad", "name": "T", "role": "viewer"}).status_code == 400
    people = client.get("/dashboard/access/users", headers=h).json()["users"]
    assert sorted(p["email"] for p in people) == ["kes@example.com", "taiwo@example.com"]

    # Taiwo signs in, then gets promoted, then removed
    client.post("/dashboard/auth/request-link", json={"email": "taiwo@example.com"})
    tok = parse_qs(urlparse(client.sent[-1][3]).query)["token"][0]
    th = {"Authorization": f"Bearer {client.post('/dashboard/auth/redeem', json={'token': tok}).json()['session_token']}"}
    assert client.get("/dashboard/settings", headers=th).status_code == 403
    r = client.post(f"/dashboard/access/users/{tid}/role", headers=h, json={"role": "operator"})
    assert r.status_code == 200 and r.json()["user"]["updated_by"] == "Kes"
    assert client.get("/dashboard/settings", headers=th).status_code == 200
    r = client.post(f"/dashboard/access/users/{tid}/remove", headers=h)
    assert r.status_code == 200 and r.json()["user"]["removed_by"] == "Kes"
    assert client.get("/dashboard/voice-performance", headers=th).status_code == 401

    kes_id = next(p["id"] for p in people if p["email"] == "kes@example.com")
    assert client.post(f"/dashboard/access/users/{kes_id}/remove", headers=h).status_code == 400
    assert client.post(f"/dashboard/access/users/{kes_id}/role", headers=h, json={"role": "viewer"}).status_code == 400
    assert client.post("/dashboard/access/users/nope/remove", headers=h).status_code == 404


# ── server CLI ───────────────────────────────────────────────────────────────

def test_cli_add_list_remove(db, capsys):
    from execution import dashboard_users as du

    @contextmanager
    def same_session():
        yield db

    with patch("app.db.get_sync_session", same_session):
        assert du.main(["add", "--email", "Kes@Example.com", "--name", "Kes", "--role", "operator"]) == 0
        assert du.main(["add", "--email", "kes@example.com", "--name", "Kes", "--role", "operator"]) == 1
        assert du.main(["list"]) == 0
        assert du.main(["remove", "--email", "kes@example.com"]) == 0
        assert du.main(["remove", "--email", "kes@example.com"]) == 1
    out = capsys.readouterr().out
    assert "Added Kes (kes@example.com) as operator" in out and "already has access" in out
    assert db.query(DashboardUser).one().removed_by == "server-cli"


@pytest.mark.parametrize("auth,expected", [
    ({"operator_id": "Kes", "role": "operator", "is_master": False}, "Kes"),
    ({"operator_id": "admin", "role": "operator", "is_master": True}, "typed-name"),
])
def test_settings_save_records_the_signed_in_name_not_the_typed_one(auth, expected):
    """spec/58: the Settings 'operator id' box must not let a signed-in person log a change under another name."""
    from unittest.mock import MagicMock

    from app.api.routes.dashboard_v2 import SaveSettingsRequest, save_settings_config
    session = MagicMock()
    save_settings_config(SaveSettingsRequest(operator_id="typed-name", values={"some_key": "1"}), auth, session)
    recorded = {call.args[1]["by"] for call in session.execute.call_args_list}
    assert recorded == {expected}
