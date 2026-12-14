"""2026-12-14: Christopher replied "No." to our "are you still interested?" email. The check read only "No. You make millions...",
with no idea what it answered, put it up as a "Call-back request" with "Staff needed: Rose", and the summary invented that he
was "unhappy with the training process". Four fixes: the model gets our last message as labelled context (never mixed into
their words, see 2026-11-17), a "no" to our offer goes to the opt-out review list as not interested instead of the call-back
card, the summary keeps to what they wrote, and the notice for an email card no longer says "Call-back request"."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.core import email_reply as em
from app.core import optout as oo
from app.services import callback_followup as svc
from tests.unit.test_callback_followup import (  # noqa: F401
    NOW,
    FakeGHL,
    add_inbound,
    run_emails,
    session,
)

OURS = ("Hi there, I've tried reaching you a couple of times and wanted to follow up regarding your interest in the "
        "Forward Deployed AI Engineer Accelerator. Are you still interested?")
HIS = "No. You make millions of dollars of of this program when one trains Claude."
FULL = f"<div>{HIS}</div><div>On Sun, Dec 13, 2026 at 9:00 PM Colaberry wrote:</div><div>{OURS}</div>"


def _conv(full_body, msgs=()):
    c = MagicMock()
    c.get_message.return_value = {"body": full_body}
    c.get_conversations_by_contact.return_value = [{"id": "conv1"}]
    c.get_conversation_messages.return_value = list(msgs)
    return c


def _run(session, conv, answer, enabled=True):  # noqa: F811
    """The real path: no injected analyze, so the context is built; the model call itself is replaced."""
    calls = []

    def fake_analyze(settings, body, now, *, context="", _client=None):
        calls.append({"body": body, "context": context})
        return answer

    cfg = {"unanswered_email_enabled": "true" if enabled else "false"}   # off = shadow: the row waits and Kes is told
    sent = []
    with patch.object(svc, "_cfg", lambda s, st, key, default: cfg.get(key, default)), \
            patch.object(svc, "analyze_email", fake_analyze), \
            patch("app.core.mode_flags.get_mode_flags", return_value=SimpleNamespace(ghl_writes_enabled=True)):
        out = svc.run_unanswered_email_check(session, SimpleNamespace(alert_email_to="kes@colaberry.com"), NOW, ghl=FakeGHL(),
                                             conv=conv, send=lambda to, subj, body, cc: sent.append((to, subj, body)), force=True)
    session.commit()
    return out, calls, sent


# ── split: their words vs our quoted email ──────────────────────────────────
def test_split_reply_keeps_his_words_and_our_quoted_email_apart():
    words, quoted = em.split_reply(FULL)
    assert words == HIS
    assert "Are you still interested?" in quoted and HIS not in quoted
    assert em.reply_text(FULL) == HIS                                    # unchanged behaviour for every other caller


def test_split_reply_with_nothing_quoted_has_no_context():
    assert em.split_reply("Please call me tomorrow") == ("Please call me tomorrow", "")


# ── the prompt: labelled, never mixed ───────────────────────────────────────
def test_prompt_labels_our_message_as_context_and_keeps_their_words_separate():
    text = svc.email_prompt_user_text(HIS, NOW, OURS)
    ours_at, theirs_at = text.index("OUR LAST MESSAGE TO THEM (context only, not their words)"), text.index("THEIR EMAIL")
    assert ours_at < theirs_at
    assert OURS in text[ours_at:theirs_at] and HIS in text[theirs_at:] and OURS not in text[theirs_at:]


def test_prompt_without_context_has_no_context_section():
    assert "OUR LAST MESSAGE" not in svc.email_prompt_user_text(HIS, NOW, "")


def test_system_prompt_asks_for_a_decline_and_forbids_invented_background():
    p = svc._EMAIL_PROMPT
    assert "declines_offer" in p and "NOT their words" in p and "Never add background" in p


# ── Christopher, end to end ─────────────────────────────────────────────────
def test_a_no_to_our_offer_goes_to_opt_out_review_not_the_callback_card(session):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    with patch.object(svc, "_review_opt_out") as review:
        out, calls, sent = _run(session, _conv(FULL), {"callback_wanted": "no", "asks_to_stop": "no", "declines_offer": "yes"})
    assert calls == [{"body": HIS, "context": calls[0]["context"]}]
    assert "Are you still interested?" in calls[0]["context"]          # the model saw what he was answering
    assert out["handled"] == 0 and out["declined"] == 1 and sent == []  # no card, no notice
    assert review.call_count == 1 and review.call_args.kwargs["kind"] == oo.NOT_INTERESTED


def test_without_a_quote_our_last_email_before_theirs_is_the_context(session):  # noqa: F811
    add_inbound(session, "m1", 45, body="No.")
    received = NOW - timedelta(minutes=45)
    msgs = [{"dateAdded": (received - timedelta(days=3)).isoformat(), "messageType": "TYPE_EMAIL", "direction": "outbound",
             "body": "<p>Old April email</p>"},
            {"dateAdded": (received - timedelta(hours=1)).isoformat(), "messageType": "TYPE_EMAIL", "direction": "outbound",
             "body": f"<p>{OURS}</p>"},
            {"dateAdded": (received - timedelta(minutes=30)).isoformat(), "messageType": "TYPE_CALL", "direction": "outbound",
             "body": ""},
            {"dateAdded": (received + timedelta(minutes=5)).isoformat(), "messageType": "TYPE_EMAIL", "direction": "outbound",
             "body": "<p>Sent after their email</p>"}]
    with patch.object(svc, "_review_opt_out"):
        _, calls, _ = _run(session, _conv("No.", msgs), {"declines_offer": "yes"})
    assert calls[0]["context"] == OURS


def test_unreadable_conversation_gives_no_context_and_still_follows_up(session):  # noqa: F811
    add_inbound(session, "m1", 45, body="Can someone call me?")
    conv = _conv("Can someone call me?")
    conv.get_conversations_by_contact.side_effect = RuntimeError("429")
    out, calls, sent = _run(session, conv, {"callback_wanted": "yes", "purpose_summary": "Asks for a call."})
    assert calls[0]["context"] == "" and out["handled"] == 1


def test_a_no_that_also_asks_for_a_call_is_still_followed_up(session):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    out, _, _ = _run(session, _conv("No to the bootcamp, but please call me about the accelerator"),
                     {"callback_wanted": "yes", "declines_offer": "yes"})
    assert out["handled"] == 1 and out["declined"] == 0


# ── the notice wording ──────────────────────────────────────────────────────
def test_the_notice_for_an_unanswered_email_is_not_called_a_callback_request(session):  # noqa: F811
    add_inbound(session, "m1", 45, body=OURS)
    _, _, sent = _run(session, _conv("I am frustrated nobody explained the payment plan"),
                      {"callback_wanted": "no", "declines_offer": "no", "purpose_summary": "Asks about the payment plan."},
                      enabled=False)
    notices = [s for s in sent if s[0] == ["kes@colaberry.com"]]
    assert len(notices) == 1
    _, subject, body = notices[0]
    assert subject == "[Cora] Unanswered email waiting for review: Jacqulyn T"
    assert "Call-back request" not in subject and "Who should reply: " in body and "Staff needed" not in body
    assert "nobody has replied" in body


def test_injected_analyze_still_gets_only_their_words(session):  # noqa: F811
    seen = []
    add_inbound(session, "m1", 45, body=OURS)
    run_emails(session, conv=_conv(FULL), analyze=lambda b: seen.append(b) or {"callback_wanted": "yes"})
    assert seen == [HIS]

