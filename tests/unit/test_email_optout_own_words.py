"""2026-11-30: "Stop fucking emailing me" set no DND and was put up for a staff call-back. Two causes: the reply sync read the
conversation LIST body (our own quoted email) instead of the lead's words, and swearing between "stop" and "emailing" hid the
request from the opt-out rules."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.core import optout as oo
from app.services import callback_followup as svc
from app.services import delivery_sync
from tests.unit.test_callback_followup import (  # noqa: F401  (fixture + helpers)
    add_inbound,
    run_emails,
    session,
)

REAL = "Stop fucking emailing me\nSent from my iPhone"
OURS = "Hello Future AI Architect (FDE), Join us for the Colaberry Open House. Date: December 3, 2026"
FULL = f"<div>Stop fucking emailing me</div><div>Sent from my iPhone</div><div>On Nov 30, 2026, X wrote:</div><div>{OURS}</div>"
NOW = datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)


# ── opt-out rules ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("words", [REAL, "stop f***ing emailing me", "Quit freaking emailing me", "stop sending me damn emails",
                                   "stop emailing me"])
def test_a_stop_request_with_swearing_is_a_clear_email_opt_out(words):
    got = oo.classify(words, "email")
    assert (got.kind, set(got.scope), got.confidence) == (oo.DND, {"email"}, oo.HIGH)


@pytest.mark.parametrize("words", ["This fucking program is great, email me the details", "Don't forget to email me",
                                   "I never received the damn email"])
def test_swearing_alone_is_not_an_opt_out(words):
    assert oo.classify(words, "email").kind != oo.DND


# ── reply sync reads the lead's own words ───────────────────────────────────
def _prep(msg, ghl, known=()):
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [(k,) for k in known]
    delivery_sync._use_own_words(db, ghl, {"c1": [msg]}, NOW - timedelta(hours=1))
    return msg["body"]


def _msg(**kw):
    return {"id": "X8", "messageType": "TYPE_EMAIL", "direction": "inbound", "dateAdded": "2026-11-30T23:57:37Z",
            "body": OURS, **kw}


def test_the_sync_replaces_our_quoted_email_with_what_the_lead_wrote():
    ghl = MagicMock()
    ghl.get_message.return_value = {"body": FULL}
    body = _prep(_msg(), ghl)
    assert body == "Stop fucking emailing me"
    assert oo.classify(body, "email").kind == oo.DND


def test_a_recorded_email_an_outbound_email_and_a_text_are_not_read_again():
    ghl = MagicMock()
    assert _prep(_msg(), ghl, known=["X8"]) == OURS
    assert _prep(_msg(direction="outbound"), ghl) == OURS
    assert _prep(_msg(messageType="TYPE_SMS"), ghl) == OURS
    ghl.get_message.assert_not_called()


def test_an_unreadable_email_keeps_the_list_text_and_does_not_raise():
    ghl = MagicMock()
    ghl.get_message.side_effect = RuntimeError("429")
    assert _prep(_msg(), ghl) == OURS


# ── the unanswered-email check ──────────────────────────────────────────────
def _own(text_):
    c = MagicMock()
    c.get_conversations_by_contact.return_value = []
    c.get_message.return_value = {"body": text_}
    return c


@pytest.mark.parametrize("words", [REAL, "I am not interested", "Do not contact me again please"])
def test_a_request_to_stop_is_not_put_up_for_a_callback(session, words):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    out, sent = run_emails(session, conv=_own(words), analyze=lambda b: {"callback_wanted": "no"})
    assert out["skipped_opt_out"] == 1 and out["handled"] == 0 and sent == []


def test_a_stop_request_only_the_model_sees_goes_to_the_opt_out_review_list(session):  # noqa: F811
    add_inbound(session, "m1", 45, body="I am so tired of your messages, enough")
    with patch.object(svc, "_review_opt_out") as review:
        out, sent = run_emails(session, conv=_own("These messages are too much, end it here"),
                               analyze=lambda b: {"callback_wanted": "no", "asks_to_stop": "yes"})
    assert out["skipped_opt_out"] == 1 and sent == [] and review.call_count == 1


def test_stop_emailing_but_call_me_is_still_followed_up(session):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    out, sent = run_emails(session, conv=_own("Please call me about the program instead, and stop emailing me"),
                           analyze=lambda b: {"callback_wanted": "yes", "asks_to_stop": "yes"})
    assert out["handled"] == 1 and len(sent) == 1


def test_a_complaint_without_a_stop_request_is_still_followed_up(session):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    out, sent = run_emails(session, conv=_own("I am frustrated that nobody explained my payment plan"),
                           analyze=lambda b: {"callback_wanted": "no", "asks_to_stop": "no"})
    assert out["handled"] == 1 and len(sent) == 1
