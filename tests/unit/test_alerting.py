"""
Unit tests for app/services/alerting.py — spec/30 additions only
(new_exception per-incident email, sales_queue_urgent routed friendly email,
and the ALERT_EMAIL_TO multi-recipient split fix). The pre-existing
evaluators in this module (queue_lag_exceeded, exception_spike, etc.) have
no prior test coverage and are out of scope here.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services.alerting import (
    _evaluate_new_exceptions,
    _evaluate_sales_queue_urgent,
    _extract_caller_turns,
    _route_sales_queue_recipients,
    _sales_queue_routing_reason,
    _send_alert_email,
    _send_sales_queue_urgent_email,
)


def _make_settings(**overrides) -> SimpleNamespace:
    base = dict(
        smtp_enabled=True,
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_use_tls=True,
        smtp_username="user",
        smtp_password="pass",
        alert_email_from="cora@colaberry.com",
        alert_email_to="kesetebeirhan@gmail.com",
        alert_email_rose="roselen@colaberry.com",
        alert_email_taiwo="taiwo@colaberry.com",
        alert_sales_queue_enabled=True,  # tests exercise the enabled path by default
        frontend_url="https://cora.colaberry.com",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# ── _route_sales_queue_recipients ───────────────────────────────────────────

def test_route_admissions_keyword_goes_to_rose():
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(
        settings, "I wanted to ask about the admissions requirements for the program."
    )
    assert recipients == ["roselen@colaberry.com"]


def test_route_payment_keyword_goes_to_taiwo():
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(
        settings, "I have a question about my IPBC payment and the invoice balance."
    )
    assert recipients == ["taiwo@colaberry.com"]


def test_route_both_keywords_goes_to_both():
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(
        settings, "I want to apply to the program but also ask about the tuition payment plan."
    )
    assert set(recipients) == {"roselen@colaberry.com", "taiwo@colaberry.com"}


def test_route_named_person_overrides_topic():
    settings = _make_settings()
    # Payment keyword present, but caller explicitly asked for Rose — name wins.
    recipients = _route_sales_queue_recipients(
        settings, "Can I please talk to Rose about my payment?"
    )
    assert recipients == ["roselen@colaberry.com"]


def test_route_both_named_goes_to_both():
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(
        settings, "I'd like to speak with either Rose or Taiwo, whoever is available."
    )
    assert set(recipients) == {"roselen@colaberry.com", "taiwo@colaberry.com"}


def test_route_name_substring_does_not_false_match():
    """'Rosetta' should not match 'Rose' — word-boundary regex required."""
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(
        settings, "My name is Rosetta and I have a general question."
    )
    assert recipients == ["roselen@colaberry.com"]  # falls through to no-signal default


def test_route_no_signal_defaults_to_rose_only():
    """Revised 2026-09-11: strictly either/or, not both. Sales Queue leads
    are inherently admissions-track calls; Taiwo is the narrower exception."""
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(settings, "Hello, just checking in.")
    assert recipients == ["roselen@colaberry.com"]


def test_route_handles_none_transcript():
    settings = _make_settings()
    recipients = _route_sales_queue_recipients(settings, None)
    assert recipients == ["roselen@colaberry.com"]


# ── _extract_caller_turns ────────────────────────────────────────────────────

def test_extract_caller_turns_ignores_bot_script():
    """Real-world bug: Cora's own scripted greeting says 'no payment, no
    pressure' (about the free preview) on nearly every call — must not
    classify on that. Only 'human:' lines should be considered."""
    transcript = (
        "bot: Hi there, no payment, no pressure, start free at our admissions page.\n"
        "human: Yes.\n"
        "bot: Great, I can set up a follow-up with Admissions.\n"
        "human: Friday works."
    )
    result = _extract_caller_turns(transcript)
    assert "payment" not in result.lower()
    assert "admissions" not in result.lower()
    assert "Yes." in result
    assert "Friday works." in result


def test_extract_caller_turns_falls_back_to_raw_when_no_speaker_prefixes():
    """Unexpected transcript format (no 'human:'/'bot:' lines) — fail open,
    classify on the whole thing rather than nothing."""
    result = _extract_caller_turns("just a plain string with no speaker labels")
    assert result == "just a plain string with no speaker labels"


def test_extract_caller_turns_handles_none():
    assert _extract_caller_turns(None) == ""


def test_route_ignores_bot_script_payment_mention():
    """The exact real-world false-positive: 'no payment, no pressure' is in
    Cora's own script on every call, not something the caller said."""
    settings = _make_settings()
    transcript = (
        "bot: You can start free anytime, no payment, no pressure. Are you 18+?\n"
        "human: Yes.\n"
        "bot: I can set up a follow-up with Admissions — Friday or Monday?\n"
        "human: Friday."
    )
    recipients = _route_sales_queue_recipients(settings, transcript)
    assert recipients == ["roselen@colaberry.com"]  # no real signal in caller's words -> default


# ── _sales_queue_routing_reason ──────────────────────────────────────────────

def test_routing_reason_names_the_person_when_asked_by_name():
    assert "Rose" in _sales_queue_routing_reason("Can I talk to Rose please?")


def test_routing_reason_describes_admissions_topic():
    reason = _sales_queue_routing_reason("I want to ask about the admissions requirements.")
    assert "admissions" in reason


def test_routing_reason_describes_payment_topic():
    reason = _sales_queue_routing_reason("question about my IPBC invoice")
    assert "payment" in reason


def test_routing_reason_describes_unclassified_fallback():
    reason = _sales_queue_routing_reason("Hello, just checking in.")
    assert "admissions" in reason


# ── _send_alert_email multi-recipient fix ───────────────────────────────────

@patch("app.services.alerting.smtplib.SMTP")
def test_send_alert_email_splits_comma_separated_recipients(mock_smtp_cls):
    settings = _make_settings(alert_email_to="a@x.com, b@y.com")
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    from datetime import datetime, timezone
    _send_alert_email(
        settings=settings, alert_id="a1", alert_type="queue_lag_exceeded",
        severity="critical", message="test", now=datetime.now(tz=timezone.utc),
    )

    assert mock_server.sendmail.call_count == 1
    args = mock_server.sendmail.call_args
    to_addrs = args[0][1]
    assert to_addrs == ["a@x.com", "b@y.com"]


@patch("app.services.alerting.smtplib.SMTP")
def test_send_alert_email_copies_alert_email_cc_but_not_on_override_sends(mock_smtp_cls):
    settings = _make_settings(alert_email_to="a@x.com", alert_email_cc="boss@x.com")
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    from datetime import datetime, timezone
    now = datetime.now(tz=timezone.utc)
    _send_alert_email(settings=settings, alert_id="a1", alert_type="queue_lag", severity="critical", message="t", now=now)
    assert mock_server.sendmail.call_args[0][1] == ["a@x.com", "boss@x.com"]
    _send_alert_email(settings=settings, alert_id="a2", alert_type="sales_queue_urgent", severity="warning", message="t",
                      now=now, to_override=["rose@x.com"])
    assert mock_server.sendmail.call_args[0][1] == ["rose@x.com"]


@patch("app.services.alerting.smtplib.SMTP")
def test_send_alert_email_to_override_bypasses_default_recipient(mock_smtp_cls):
    settings = _make_settings(alert_email_to="kesetebeirhan@gmail.com")
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    from datetime import datetime, timezone
    _send_alert_email(
        settings=settings, alert_id="a1", alert_type="sales_queue_urgent",
        severity="warning", message="test", now=datetime.now(tz=timezone.utc),
        to_override=["roselen@colaberry.com"],
    )

    to_addrs = mock_server.sendmail.call_args[0][1]
    assert to_addrs == ["roselen@colaberry.com"]


@patch("app.services.alerting.smtplib.SMTP")
def test_send_alert_email_skips_when_smtp_disabled(mock_smtp_cls):
    settings = _make_settings(smtp_enabled=False)
    from datetime import datetime, timezone
    _send_alert_email(
        settings=settings, alert_id="a1", alert_type="x", severity="warning",
        message="test", now=datetime.now(tz=timezone.utc),
    )
    mock_smtp_cls.assert_not_called()


# ── _send_sales_queue_urgent_email friendly template ────────────────────────

@patch("app.services.alerting.smtplib.SMTP")
def test_sales_queue_urgent_email_is_friendly_not_generic(mock_smtp_cls):
    """No 'Alert ID' / 'Cora Alert' / 'log in to the dashboard' system-alert
    framing — Rose and Taiwo aren't Cora operators."""
    settings = _make_settings()
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    _send_sales_queue_urgent_email(
        settings=settings, to_addrs=["roselen@colaberry.com"], cc_addrs=None,
        lead_name="Jane Doe", phone="+15551234567", intent="callback_with_time",
        call_time_str="2026-09-11T00:09:05+00:00",
        transcript_excerpt="I'd like to know about the admissions requirements.",
        routing_reason="the call sounded admissions-related",
        callback_note="Cora already has a follow-up call scheduled for 2026-09-12T15:00:00 UTC.",
    )

    sent = mock_server.sendmail.call_args[0][2]  # raw message string
    assert "Alert ID" not in sent
    assert "Cora Alert" not in sent
    assert "log in to the dashboard" not in sent.lower()
    assert "Jane Doe needs a follow-up" in sent
    assert "+15551234567" in sent
    assert "admissions requirements" in sent
    assert "already has a follow-up call scheduled" in sent
    assert "Check this lead's GHL account" in sent
    assert "http" not in sent.lower()  # no dashboard link — GHL lookup instead


@patch("app.services.alerting.smtplib.SMTP")
def test_sales_queue_urgent_email_ccs_when_cc_addrs_given(mock_smtp_cls):
    """The evaluator currently always passes cc_addrs=None (Kes asked not to
    be CC'd, 2026-09-11) — this test covers the CC mechanism itself, which
    stays available for if that preference changes again."""
    settings = _make_settings()
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    _send_sales_queue_urgent_email(
        settings=settings, to_addrs=["roselen@colaberry.com"],
        cc_addrs=["kesetebeirhan@gmail.com"],
        lead_name="Jane Doe", phone="+15551234567", intent="callback_with_time",
        call_time_str="2026-09-11T00:09:05+00:00",
        transcript_excerpt="admissions question",
        routing_reason="the call sounded admissions-related",
        callback_note="",
    )

    envelope_addrs = mock_server.sendmail.call_args[0][1]
    assert set(envelope_addrs) == {"roselen@colaberry.com", "kesetebeirhan@gmail.com"}
    sent = mock_server.sendmail.call_args[0][2]
    assert "Cc: kesetebeirhan@gmail.com" in sent


@patch("app.services.alerting.smtplib.SMTP")
def test_sales_queue_urgent_email_falls_back_to_phone_when_no_name(mock_smtp_cls):
    settings = _make_settings()
    mock_server = MagicMock()
    mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_server)
    mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

    _send_sales_queue_urgent_email(
        settings=settings, to_addrs=["taiwo@colaberry.com"], cc_addrs=None,
        lead_name="", phone="+15551234567", intent="callback_request",
        call_time_str="2026-09-11T00:09:05+00:00",
        transcript_excerpt="question about payment",
        routing_reason="the call sounded payment/IPBC-related",
        callback_note="",
    )

    sent = mock_server.sendmail.call_args[0][2]
    # Subject falls back to phone when there's no lead name; body falls back
    # to the generic "A lead" (phone still appears in the Phone: line).
    assert "Subject: Urgent lead needs follow-up - +15551234567" in sent
    assert "A lead needs a follow-up from you." in sent
    assert "Phone: +15551234567" in sent


# ── _evaluate_new_exceptions ─────────────────────────────────────────────────

def _mock_session_dispatch(fetchall_by_query=None, fetchone_by_query=None):
    """
    Build a MagicMock session whose .execute(text(sql), params) inspects the
    SQL text for a caller-supplied substring key and returns the matching
    canned result. Falls back to an empty MagicMock for unmatched queries.
    """
    fetchall_by_query = fetchall_by_query or {}
    fetchone_by_query = fetchone_by_query or {}

    def _execute(clause, params=None):
        sql = str(clause)
        result = MagicMock()
        result.fetchall.return_value = []
        result.fetchone.return_value = None
        for key, rows in fetchall_by_query.items():
            if key in sql:
                result.fetchall.return_value = rows
        for key, row in fetchone_by_query.items():
            if key in sql:
                result.fetchone.return_value = row
        return result

    session = MagicMock()
    session.execute.side_effect = _execute
    return session


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_old_exception_seeds_without_emailing(mock_send):
    """Backlog (created well before the cutoff) stays silent — regardless of
    ledger state, which no longer matters at all to this decision."""
    from datetime import datetime, timedelta, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    old_created_at = (now - timedelta(hours=2)).replace(tzinfo=None)
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM exceptions": [
                ("exc-1", "call_analysis_failed", "critical", "call", "call-1", {"error": "x"}, old_created_at),
            ]
        },
    )
    _evaluate_new_exceptions(session, settings, now)

    session.add.assert_called_once()
    mock_send.assert_not_called()


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_fresh_exception_emails_even_on_very_first_run(mock_send):
    """Regression test for 2026-09-14: an exception created moments ago must
    email immediately even when it's the very first exception this
    evaluator has ever seen (ledger completely empty) — the old is_first_run
    flag silently swallowed exactly this case."""
    from datetime import datetime, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    fresh_created_at = now.replace(tzinfo=None)
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM exceptions": [
                ("exc-2", "send_sms_failed", "warning", "lead", "+15551234567", {"error": "timeout"}, fresh_created_at),
            ]
        },
    )
    _evaluate_new_exceptions(session, settings, now)

    session.add.assert_called_once()
    mock_send.assert_called_once()
    kwargs = mock_send.call_args.kwargs
    assert kwargs["alert_type"] == "new_exception"
    assert kwargs["alert_id"] == "exc-2"
    assert kwargs["severity"] == "warning"
    assert "send_sms_failed" in kwargs["message"]


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_downtime_catchup_backlog_stays_silent(mock_send):
    """A pile of old exceptions discovered after the metrics worker comes
    back from downtime must stay silent even though the ledger is already
    non-empty (simulated here — ledger state is no longer consulted at
    all) — the flood case the old is_first_run flag didn't cover."""
    from datetime import datetime, timedelta, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    old_created_at = (now - timedelta(hours=6)).replace(tzinfo=None)
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM exceptions": [
                ("exc-3", "ghl_write_failed", "critical", "call", "call-3", {"error": "x"}, old_created_at),
                ("exc-4", "ghl_write_failed", "critical", "call", "call-4", {"error": "x"}, old_created_at),
            ]
        },
    )
    _evaluate_new_exceptions(session, settings, now)

    assert session.add.call_count == 2
    mock_send.assert_not_called()


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_same_type_while_one_is_open_sends_no_second_email(mock_send):
    """One alert per problem (2026-12-09: 14 emails for one GHL outage). Another open exception of the same type was
    already emailed, so this one is recorded (ledger row) but not emailed."""
    from datetime import datetime, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    session = _mock_session_dispatch(
        fetchall_by_query={"FROM exceptions": [
            ("exc-6", "shared_voice_no_result", "warning", "handoff", "h-6", {}, now.replace(tzinfo=None))]},
        fetchone_by_query={"e2.type = :type": (1,)},
    )
    _evaluate_new_exceptions(session, settings, now)

    session.add.assert_called_once()        # still marked as seen, so it never emails later either
    mock_send.assert_not_called()


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_first_of_a_type_emails_and_the_check_is_by_type(mock_send):
    """No other open, already-emailed exception of this type: it emails. The check asks about this type only and
    excludes the exception itself."""
    from datetime import datetime, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    session = _mock_session_dispatch(
        fetchall_by_query={"FROM exceptions": [
            ("exc-7", "shared_voice_no_result", "warning", "handoff", "h-7", {}, now.replace(tzinfo=None))]},
    )
    _evaluate_new_exceptions(session, settings, now)

    mock_send.assert_called_once()
    check = [c for c in session.execute.call_args_list if "e2.type = :type" in str(c.args[0])]
    assert len(check) == 1 and check[0].args[1] == {"type": "shared_voice_no_result", "id": "exc-7"}


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_backlog_is_silent_without_asking_about_siblings(mock_send):
    from datetime import datetime, timedelta, timezone
    settings = _make_settings()
    now = datetime.now(tz=timezone.utc)
    session = _mock_session_dispatch(
        fetchall_by_query={"FROM exceptions": [
            ("exc-8", "shared_voice_no_result", "warning", "handoff", "h-8", {}, (now - timedelta(hours=1)).replace(tzinfo=None))]},
    )
    _evaluate_new_exceptions(session, settings, now)

    mock_send.assert_not_called()
    assert not [c for c in session.execute.call_args_list if "e2.type = :type" in str(c.args[0])]


@patch("app.services.alerting._send_alert_email")
def test_new_exceptions_no_open_rows_no_email(mock_send):
    from datetime import datetime, timezone
    settings = _make_settings()
    session = _mock_session_dispatch(
        fetchall_by_query={"FROM exceptions": []},
    )
    _evaluate_new_exceptions(session, settings, datetime.now(tz=timezone.utc))

    session.add.assert_not_called()
    mock_send.assert_not_called()


# ── _evaluate_sales_queue_urgent ─────────────────────────────────────────────
# Row shape: contact_id, intent, transcript, call_time,
#            next_callback_at, next_callback_reason, phone, lead_name
# (no sales_outcome column in the row — it's a query-level filter now, not a
# Python-level branch; fire-once dedup isn't tracked against resolution
# afterward, but a lead already resolved *before* this cycle runs is
# excluded from the result set entirely. Revised 2026-09-11 per Kes.)

@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_query_excludes_already_resolved_leads(mock_send):
    """SQL-level guard: this evaluator's query isn't runnable against SQLite
    (DISTINCT ON, jsonb ops), so the ls.sales_outcome IS NULL filter can't be
    exercised end-to-end here — assert it's still present in the query text
    so a future edit can't silently drop it."""
    from datetime import datetime, timezone
    settings = _make_settings()
    session = _mock_session_dispatch(fetchall_by_query={"FROM call_events": []})
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    queries = [str(c.args[0]) for c in session.execute.call_args_list if "FROM call_events" in str(c.args[0])]
    assert len(queries) == 1
    assert "ls.sales_outcome IS NULL" in queries[0]


@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_new_lead_emails_and_creates_alert(mock_send):
    from datetime import datetime, timezone
    settings = _make_settings()
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM call_events": [
                ("+15082722326", "callback_with_time", "I need a callback about payment",
                 datetime.now(tz=timezone.utc), None, None,
                 "+15082722326", None),
            ]
        },
        fetchone_by_query={"FROM alert_events": None},  # no existing alert row
    )
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    session.add.assert_called_once()
    added_row = session.add.call_args.args[0]
    assert added_row.status == "resolved"  # fire-once tombstone, not a live lifecycle state
    mock_send.assert_called_once()
    kwargs = mock_send.call_args.kwargs
    assert kwargs["to_addrs"] == ["taiwo@colaberry.com"]
    assert kwargs["cc_addrs"] is None  # Kes asked not to be CC'd (2026-09-11)
    assert kwargs["phone"] == "+15082722326"
    assert kwargs["callback_note"] == ""


@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_includes_already_booked_callback_time(mock_send):
    """When Cora already scheduled a launch_outbound_call for this contact
    (e.g. callback_with_time extracted a specific promised time), the email
    must say so, and when — so Rose/Taiwo don't double-book."""
    from datetime import datetime, timezone
    settings = _make_settings()
    booked_at = datetime(2026, 9, 12, 15, 0, tzinfo=timezone.utc)
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM call_events": [
                ("+15082722326", "callback_with_time", "call me back at 3pm about admissions",
                 datetime.now(tz=timezone.utc), booked_at, "callback_with_time",
                 "+15082722326", "Jane Doe"),
            ]
        },
        fetchone_by_query={"FROM alert_events": None},
    )
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    mock_send.assert_called_once()
    kwargs = mock_send.call_args.kwargs
    assert kwargs["lead_name"] == "Jane Doe"
    assert "already has a follow-up call scheduled" in kwargs["callback_note"]
    assert "2026-09-12T15:00:00" in kwargs["callback_note"]
    assert "callback_with_time" in kwargs["callback_note"]


@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_already_sent_skips_forever(mock_send):
    """Fire-once: any existing alert_events row for this contact_id blocks a
    resend, regardless of status — not re-checked against sales_outcome."""
    from datetime import datetime, timezone
    settings = _make_settings()
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM call_events": [
                ("+15082722326", "callback_with_time", "payment question",
                 datetime.now(tz=timezone.utc), None, None,
                 "+15082722326", None),
            ]
        },
        fetchone_by_query={"FROM alert_events": (1,)},  # already sent, any status
    )
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    session.add.assert_not_called()
    mock_send.assert_not_called()


@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_no_qualifying_leads_no_op(mock_send):
    from datetime import datetime, timezone
    settings = _make_settings()
    session = _mock_session_dispatch(fetchall_by_query={"FROM call_events": []})
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    session.add.assert_not_called()
    mock_send.assert_not_called()


@patch("app.services.alerting._send_sales_queue_urgent_email")
def test_sales_queue_urgent_disabled_is_a_no_op(mock_send):
    """alert_sales_queue_enabled=False gates this whole evaluator off."""
    from datetime import datetime, timezone
    settings = _make_settings(alert_sales_queue_enabled=False)
    session = _mock_session_dispatch(
        fetchall_by_query={
            "FROM call_events": [
                ("+15082722326", "callback_with_time", "payment question",
                 datetime.now(tz=timezone.utc), None, None,
                 "+15082722326", None),
            ]
        },
    )
    _evaluate_sales_queue_urgent(session, settings, datetime.now(tz=timezone.utc))

    session.execute.assert_not_called()
    session.add.assert_not_called()
    mock_send.assert_not_called()

