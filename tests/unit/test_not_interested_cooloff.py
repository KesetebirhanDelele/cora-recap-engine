"""'Not interested' / 'wrong number' ends the cycle, with a 60-day cool-off (spec/36). DB tests are opt-in."""
# ruff: noqa: F811  (the imported `session` fixture is also the test argument)
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.services import stop_memory as sm
from tests.unit.test_optout import (  # noqa: F401  (fixture)
    SETTINGS,
    FakeGHL,
    _lead,
    _msg,
    db,
    session,
)

PHONE, GHL_ID = "+15550100123", "ghlAbc123XyZ"


@pytest.mark.parametrize("value,key", [
    ("+15550100123", PHONE), ("(555) 010-0123", PHONE), ("15550100123", PHONE), (GHL_ID, ""), ("12345", ""), ("", ""),
    (None, ""), ("a1b2c3d4e5f6", ""),
])
def test_phone_key(value, key):
    assert sm.phone_key(value) == key


def _ghl():
    return FakeGHL({GHL_ID: {"id": GHL_ID, "phone": PHONE, "dnd": False, "dndSettings": {}, "tags": []}})


def _job(session, contact, job_type="launch_outbound_call"):
    jid = str(uuid.uuid4())
    session.execute(text(
        "INSERT INTO scheduled_jobs (id, job_type, entity_type, entity_id, run_at, status, payload_json, version, created_at, updated_at) "
        "VALUES (:i, :t, 'lead', :c, now(), 'pending', CAST(:p AS jsonb), 0, now(), now())"),
        {"i": jid, "t": job_type, "c": contact, "p": '{"contact_id": "%s"}' % contact})
    session.commit()
    return jid


def _status(session, jid):
    return session.execute(text("SELECT status FROM scheduled_jobs WHERE id=:i"), {"i": jid}).scalar()


def _state(session, contact=PHONE):
    return tuple(session.execute(text("SELECT status, do_not_call, invalid FROM lead_state WHERE contact_id=:c"), {"c": contact}).fetchone())


def _reply(session, body, ghl=None, mid="m1"):
    from app.services import optout

    return optout.handle_reply(session, SETTINGS, ghl or _ghl(), channel="sms", message=_msg(body, mid), contact_id=GHL_ID)


@db
@pytest.mark.parametrize("body,state,kind", [
    ("Not interested", ("closed", False, False), "not_interested"),
    ("wrong number", ("closed", False, True), "wrong_number"),
    ("stop calling me", ("closed", True, False), None),
])
def test_a_reply_under_the_ghl_id_stops_the_lead_filed_by_phone(session, body, state, kind):
    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    jobs = [_job(session, PHONE, t) for t in ("launch_outbound_call", "send_sms", "send_email")]
    assert _reply(session, body) == "applied"
    assert _state(session) == state
    assert [_status(session, j) for j in jobs] == ["cancelled"] * 3
    if kind:
        assert sm.contact_hold(session, None, PHONE).kind == kind


@db
def test_a_long_reply_waits_for_review_and_holds_calls_and_sends_meanwhile(session):
    from app.services import optout

    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    jid = _job(session, PHONE)
    assert _reply(session, "I am not interested. " + "Some more words about my week. " * 12) == "review"
    assert _status(session, jid) == "pending" and _state(session)[0] == "active"
    assert sm.contact_hold(session, None, PHONE).kind == "review"
    assert "awaiting review" in optout.cora_block_reason(session, [PHONE], "email")
    rid = session.execute(text("SELECT id FROM optout_actions")).scalar()
    optout.review_dismiss(session, rid, "op")
    assert sm.contact_hold(session, None, PHONE) is None and optout.cora_block_reason(session, [PHONE], "email") is None


@db
@pytest.mark.parametrize("confidence,result,hold", [(0.95, "applied", "not_interested"), (0.6, "review", "review")])
def test_a_model_judged_not_interested_closes_when_sure_else_holds(session, confidence, result, hold):
    from app.services import optout

    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    with patch.object(optout, "llm_judge", return_value=("not_interested", confidence, "declines")):
        assert _reply(session, "I have had enough already") == result
    assert sm.contact_hold(session, None, PHONE).kind == hold


@db
def test_when_ghl_cannot_be_read_the_reply_goes_to_review_and_is_not_lost(session):
    class Broken(FakeGHL):
        def get_contact(self, cid):
            raise RuntimeError("GHL down")

    assert _reply(session, "Not interested", ghl=Broken()) == "review"


def _age(session, days):
    session.execute(text("UPDATE optout_actions SET created_at = :t"), {"t": datetime.now(tz=timezone.utc) - timedelta(days=days)})
    session.commit()


@db
@pytest.mark.parametrize("days,held", [(1, True), (59, True), (61, False)])
def test_not_interested_lapses_after_the_cool_off(session, days, held):
    from app.services import optout

    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    _reply(session, "no thanks")
    _age(session, days)
    assert (sm.contact_hold(session, None, PHONE) is not None) is held
    assert sm.cooled_off(session, None, PHONE) is (not held)
    session.execute(text("UPDATE lead_state SET status='active'"))
    assert (optout.cora_block_reason(session, [PHONE, GHL_ID], "sms") is not None) is held


@db
def test_a_wrong_number_never_lapses(session):
    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    _reply(session, "wrong number")
    _age(session, 400)
    assert sm.contact_hold(session, None, PHONE).kind == "wrong_number"


@db
@pytest.mark.parametrize("days,scheduled,status", [(10, 0, "closed"), (70, 1, "active")])
def test_a_ghl_re_send_is_refused_inside_the_cool_off_and_reopens_after_it(session, days, scheduled, status):
    from sqlalchemy import select

    from app.core.campaigns import enter_campaign
    from app.models.lead_state import LeadState

    _lead(session, PHONE, normalized_phone=PHONE, status="active")
    _reply(session, "not interested")
    _age(session, days)
    lead = session.scalars(select(LeadState).where(LeadState.contact_id == PHONE)).first()
    with patch("app.worker.jobs.voicemail_jobs._slot_aware_run_at", return_value=datetime.now(tz=timezone.utc)):
        enter_campaign(session, lead, "cold_lead")
    n = session.execute(text("SELECT count(*) FROM scheduled_jobs WHERE job_type='launch_outbound_call' AND status='pending'")).scalar()
    assert n == scheduled and _state(session)[0] == status


@db
def test_a_call_answered_not_interested_also_holds_a_re_send(session):
    _lead(session, PHONE, normalized_phone=PHONE, status="closed")
    session.execute(text(
        "INSERT INTO call_events (id, call_id, contact_id, direction, status, detected_intent, dedupe_key, created_at) "
        "VALUES (:i, 'c-1', :c, 'outbound', 'completed', 'not_interested', 'k-1', now())"), {"i": str(uuid.uuid4()), "c": PHONE})
    session.commit()
    assert sm.contact_hold(session, None, PHONE).kind == "not_interested"


# ── dial-time check (no database) ────────────────────────────────────────────

@pytest.mark.parametrize("kind,callback,cancelled,released,dialled_on", [
    ("not_interested", False, True, False, False),
    ("review", False, False, True, False),
    ("not_interested", True, False, False, True),      # a call the lead asked for afterwards still goes
    ("wrong_number", True, True, False, False),
])
def test_the_dial_job_respects_the_hold(kind, callback, cancelled, released, dialled_on):
    from unittest.mock import MagicMock

    from app.services import call_gate
    from app.worker.jobs.outbound_jobs import launch_outbound_call_job
    from tests.unit.test_outbound_jobs import _make_flags, _make_mock_job, _make_settings

    mock_session, job = MagicMock(), _make_mock_job(phone="+15550004444")
    jobs = "app.worker.jobs.outbound_jobs."
    with patch(jobs + "get_sync_session") as cm, patch(jobs + "claim_job", return_value=job), patch(jobs + "mark_running"), \
            patch(jobs + "get_settings", return_value=_make_settings()), patch(jobs + "get_worker_id", return_value="w"), \
            patch(jobs + "_is_do_not_call", return_value=False), patch(jobs + "_has_spam_likely_tag", return_value=False), \
            patch(jobs + "create_exception"), patch(jobs + "release_job_to_pending") as release, \
            patch("app.worker.claim.cancel_job") as cancel, patch("app.core.intent_actions._cancel_contact_jobs"), \
            patch("app.core.mode_flags.get_mode_flags", return_value=_make_flags()), \
            patch("app.core.call_policy.is_lead_requested_callback", return_value=callback), \
            patch.object(sm, "contact_hold", return_value=sm.Hold(kind, "reason")), \
            patch.object(call_gate, "enabled", return_value=True), \
            patch.object(call_gate, "check", return_value=call_gate.GateResult("block", "stop here", False)), \
            patch.object(call_gate, "apply_block") as reached_next_guard:
        cm.return_value.__enter__ = MagicMock(return_value=mock_session)
        cm.return_value.__exit__ = MagicMock(return_value=False)
        launch_outbound_call_job(job.id)
    assert (cancel.called, release.called, reached_next_guard.called) == (cancelled, released, dialled_on)
