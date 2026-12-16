"""Spec/50 addendum 2026-12-16: callback requests on GHL voice agent calls that nobody handled -> one follow-up each.

Found live: Gbenga Oyefeso (2026-12-11, "Please call me back") and Delicia Rayford (12-11, "Please call me") were not called,
texted or emailed for 5 days. SQLite stands in for Postgres; GHL reads are fakes. No network, no real sends.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.models.call_event import CallEvent
from app.models.callback_followup import CallbackFollowup
from app.services import callback_followup as svc
from tests.unit.test_callback_followup import CT, DIR, NOW, FakeConv, FakeGHL, session  # noqa: F401

ROSE = next(p for p in DIR if p["key"] == "roselen")
GBENGA = ("bot:Hi GBENGA, this is Colaberry's AI assistant. Am I speaking with GBENGA?\nhuman:Mhmm.\n"
          "bot:Full access is one hundred forty-nine dollars a month.\n"
          "human:Please call me back I want to pick up your call. Thank you.\n"
          "bot:No problem. I'll set up a callback for you so our team can reach out.")
CHAT = "bot:Hi, how have you been?\nhuman:Good. What is the cost?\nbot:One hundred ninety-nine a month.\nhuman:Okay, thanks."


class GHL(FakeGHL):
    def __init__(self, appointments=None, **kw):
        super().__init__(**kw)
        self.appointments = appointments if appointments is not None else []

    def list_contact_appointments(self, cid):
        if isinstance(self.appointments, Exception):
            raise self.appointments
        return self.appointments


class BrokenConv(FakeConv):
    def get_conversations_by_contact(self, cid, limit=5):
        raise RuntimeError("401")


def add_call(session, *, minutes_ago=60, transcript=GBENGA, intent="callback_request", status="completed",  # noqa: F811
             dialer="shared_voice_agent", outcome=None, call_id=None):
    cid = call_id or f"ghl-{uuid.uuid4().hex[:8]}"
    raw = {"dialer": dialer, "ghl_contact_id": "GHLC1", "phone_number_to": "+17205550100", "lead_name": "Gbenga Oyefeso",
           "summary": "The lead asked about cost and requested a callback."}
    if outcome is not None:
        raw["ghl_outcome"] = outcome
    if dialer is None:
        raw.pop("dialer")
    session.add(CallEvent(id=str(uuid.uuid4()), call_id=cid, dedupe_key=cid, contact_id="+17205550100", direction="outbound",
                          status=status, transcript=transcript, duration_seconds=121, detected_intent=intent,
                          start_time_utc=NOW - timedelta(minutes=minutes_ago), campaign_name="Cold Lead", lead_name="Gbenga Oyefeso",
                          raw_payload_json=raw, created_at=NOW))
    session.commit()
    return cid


def check(session, ghl=None, conv=None, *, enabled=False, force=True, now=NOW, every=None):  # noqa: F811
    sent = []
    cfg = {"callback_followup_enabled": "true" if enabled else "false"}
    if every:
        cfg["ghl_callback_check_minutes"] = str(every)
    with patch.object(svc, "_cfg", lambda s, st, key, default: cfg.get(key, default)), \
            patch("app.core.mode_flags.get_mode_flags", return_value=SimpleNamespace(ghl_writes_enabled=True)):
        out = svc.run_ghl_callback_check(session, SimpleNamespace(alert_email_to="kes@colaberry.com"), now, ghl=ghl or GHL(),
                                         conv=conv or FakeConv([]), send=lambda to, subj, body, cc: sent.append((to, subj)),
                                         force=force)
    session.commit()
    return out, sent


def rows(session):  # noqa: F811
    return session.execute(select(CallbackFollowup)).scalars().all()


# ── the live case ───────────────────────────────────────────────────────────
def test_gbenga_unhandled_request_is_put_up_once_for_rose_waiting_for_approval(session):  # noqa: F811
    cid = add_call(session)
    out, sent = check(session)
    assert out["handled"] == 1
    [row] = rows(session)
    assert row.source == "call" and row.source_id == cid and row.contact_id == "GHLC1"
    assert row.staff_key == "roselen" and row.status == "dry_run" and row.approval_status == "pending"
    assert row.action == "email_staff" and row.requested_time in (None, "")          # no time was said: email, no booking
    out2, _ = check(session)                                                          # next pass: nothing new
    assert out2["handled"] == 0 and len(rows(session)) == 1


def test_switch_on_emails_rose_when_no_time_was_given(session):  # noqa: F811
    add_call(session)
    out, sent = check(session, enabled=True)
    assert out["handled"] == 1 and rows(session)[0].status == "done"
    assert any(to == [ROSE["email"]] for to, _ in sent)


def test_a_clear_time_with_a_free_slot_is_booked_when_the_switch_is_on(session):  # noqa: F811
    tx = "human:Please call me back tomorrow at 10 am.\nbot:Sure."
    add_call(session, transcript=tx)
    free = datetime(2026, 11, 10, 10, 0, tzinfo=CT).isoformat()
    ghl = GHL(slots=[free])
    out, _ = check(session, ghl=ghl, enabled=True)
    [row] = rows(session)
    assert out["handled"] == 1 and row.action == "book" and row.requested_time == "2026-11-10T10:00"
    assert len(ghl.booked) == 1


# ── already handled: nothing put up ─────────────────────────────────────────
def test_booking_confirmed_on_the_call_is_skipped(session):  # noqa: F811
    add_call(session, outcome={"booking": "confirmed", "appointments": [{"appointment_id": "A"}], "transfers": []})
    out, _ = check(session)
    assert out["booked_on_call"] == 1 and rows(session) == []


def test_transfer_attempt_is_left_to_the_check_transfer_task(session):  # noqa: F811
    add_call(session, outcome={"booking": "none", "appointments": [], "transfers": ["admissions_transfer_roselen"]})
    out, _ = check(session)
    assert out["transfer_task"] == 1 and rows(session) == []


def test_appointment_made_after_the_call_is_skipped(session):  # noqa: F811
    add_call(session, minutes_ago=60)
    added = (NOW - timedelta(minutes=20)).astimezone(CT).replace(tzinfo=None).isoformat()
    out, _ = check(session, ghl=GHL(appointments=[{"dateAdded": added, "appointmentStatus": "confirmed"}]))
    assert out["appointment_booked"] == 1 and rows(session) == []


def test_a_cancelled_or_older_appointment_does_not_count(session):  # noqa: F811
    add_call(session, minutes_ago=60)
    old = (NOW - timedelta(days=3)).astimezone(CT).replace(tzinfo=None).isoformat()
    new = (NOW - timedelta(minutes=20)).astimezone(CT).replace(tzinfo=None).isoformat()
    out, _ = check(session, ghl=GHL(appointments=[{"dateAdded": old, "appointmentStatus": "confirmed"},
                                                  {"dateAdded": new, "appointmentStatus": "cancelled"}]))
    assert out["handled"] == 1


def test_staff_call_after_the_ai_call_is_skipped(session):  # noqa: F811
    add_call(session, minutes_ago=60)
    msg = {"messageType": "TYPE_CALL", "direction": "outbound", "userId": ROSE["ghl_id"],
           "dateAdded": (NOW - timedelta(minutes=10)).isoformat()}
    out, _ = check(session, conv=FakeConv([msg]))
    assert out["staff_reached"] == 1 and rows(session) == []


def test_stop_request_or_wrong_number_is_never_put_up(session):  # noqa: F811
    add_call(session, intent="do_not_call")
    out, _ = check(session)
    assert out["stopped"] == 1 and rows(session) == []


# ── what is looked at ───────────────────────────────────────────────────────
def test_no_request_in_the_lead_words_is_left_alone(session):  # noqa: F811
    add_call(session, transcript=CHAT, intent="partial_engagement")
    out, _ = check(session)
    assert out["no_request"] == 1 and rows(session) == []


@pytest.mark.parametrize("kw", [{"dialer": None}, {"status": "voicemail"}, {"minutes_ago": 10}, {"minutes_ago": 60 * 24 * 4}])
def test_synthflow_unanswered_too_fresh_or_too_old_calls_are_not_looked_at(session, kw):  # noqa: F811
    add_call(session, **kw)
    out, _ = check(session)
    assert out["seen"] == 0 and rows(session) == []


def test_unreadable_conversation_and_appointments_still_put_the_request_up(session):  # noqa: F811
    add_call(session)
    out, _ = check(session, ghl=GHL(appointments=RuntimeError("500")), conv=BrokenConv([]))
    assert out["handled"] == 1 and len(rows(session)) == 1


def test_runs_only_in_the_first_two_minutes_of_each_interval(session):  # noqa: F811
    add_call(session)
    out, _ = check(session, force=False, now=NOW.replace(minute=7), every=15)
    assert out["throttled"] and rows(session) == []
    out, _ = check(session, force=False, now=NOW.replace(minute=15), every=15)
    assert out["handled"] == 1
