"""Delivery health (spec/35): pure rules + (opt-in, WRONG_DATE_TEST_DATABASE_URL) the GHL sync, hand-off
matching, call outcomes, replies, and the scheduled silence alert (cc Ali)."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

from app.core import channel_health as ch

UTC = timezone.utc
NOW = datetime(2026, 10, 3, 15, 0, tzinfo=UTC)
TH = ch.Thresholds()


# ───────────────────────── pure rules ─────────────────────────

@pytest.mark.parametrize("raw,want", [
    ("delivered", ch.DELIVERED), ("read", ch.DELIVERED), ("undelivered", ch.FAILED), ("failed", ch.FAILED),
    ("sent", ch.PENDING), ("queued", ch.PENDING), (None, ch.PENDING), ("", ch.PENDING)])
def test_sms_outcome(raw, want):
    assert ch.sms_outcome(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("delivered", ch.DELIVERED), ("opened", ch.DELIVERED), ("clicked", ch.DELIVERED),
    ("bounced", ch.FAILED), ("rejected", ch.FAILED), ("sent", ch.PENDING), (None, ch.PENDING)])
def test_email_outcome(raw, want):
    assert ch.email_outcome(raw) == want


def test_extract_twilio_error_from_a_ghl_message():
    m = {"status": "undelivered", "meta": {"error": "Error 30003 - Number unreachable or out of service."}}
    assert ch.extract_error(m).startswith("30003 Number unreachable")
    assert ch.extract_error({"status": "delivered"}) is None


@pytest.mark.parametrize("reason,dur,want", [
    ("voicemail", 32, ch.DELIVERED), ("human_goodbye", 40, ch.DELIVERED), ("human_pick_up_cut_off", 33, ch.DELIVERED),
    ("agent_goodbye", 90, ch.DELIVERED), ("undefined", 14, ch.DELIVERED), ("undefined", 2, ch.FAILED),
    ("recovery_unresolved", 0, ch.FAILED), ("Failed to start outbound call", 0, ch.FAILED), (None, 0, ch.FAILED)])
def test_call_outcome(reason, dur, want):
    assert ch.call_outcome(reason, dur) == want


def _stats(**kw):
    base = dict(channel="sms", last_delivered_at=NOW - timedelta(hours=1))
    base.update(kw)
    return ch.ChannelStats(**base)


def test_the_sms_outage_pattern_is_red_even_though_attempts_look_healthy():
    # 15,000-style: lots handed over, nothing delivered, nothing failed either (workflow matched nothing)
    s = ch.evaluate(_stats(sent=40, delivered=0, failed=0, unconfirmed=40, last_delivered_at=None), NOW, TH, 100)
    assert s.level == ch.RED and any("not confirmed" in r for r in s.reasons)


def test_silence_thresholds_are_two_and_a_half_days():
    assert ch.evaluate(_stats(last_delivered_at=NOW - timedelta(hours=59)), NOW, TH, 100).level == ch.AMBER
    assert ch.evaluate(_stats(last_delivered_at=NOW - timedelta(hours=61)), NOW, TH, 100).level == ch.RED
    assert ch.evaluate(_stats(last_delivered_at=NOW - timedelta(hours=10)), NOW, TH, 100).level == ch.GREEN
    assert ch.evaluate(_stats(last_delivered_at=NOW - timedelta(hours=40)), NOW, TH, 100).level == ch.AMBER


def test_low_delivery_rate_needs_volume_and_new_tracker_is_not_judged():
    assert ch.evaluate(_stats(sent=30, delivered=10, failed=20), NOW, TH, 100).level == ch.RED       # 33%
    assert ch.evaluate(_stats(sent=30, delivered=25, failed=5), NOW, TH, 100).level == ch.AMBER      # 83%
    assert ch.evaluate(_stats(sent=5, delivered=1, failed=4), NOW, TH, 100).level == ch.GREEN        # too few to judge
    fresh = _stats(last_delivered_at=None)
    assert ch.evaluate(fresh, NOW, TH, 2).level == ch.GREEN          # empty brand-new tracker is not a dead channel
    assert ch.evaluate(_stats(last_delivered_at=None), NOW, TH, 72).level == ch.RED


def test_a_recovered_channel_stops_alerting_before_the_24h_rate_rolls_off():
    """GHL's SMS lockout (2026-10-15/16): sending was back, but the 24 h share stayed at 7% and the alert stayed RED a day."""
    lagging = dict(sent=239, delivered=11, failed=157, unconfirmed=0)
    assert ch.evaluate(_stats(**lagging), NOW, TH, 100).level == ch.RED                                     # still failing now
    assert ch.evaluate(_stats(**lagging, recent_delivered=3, recent_failed=2), NOW, TH, 100).level == ch.RED  # 60% of 5 recent
    assert ch.evaluate(_stats(**lagging, recent_delivered=2, recent_failed=0), NOW, TH, 100).level == ch.RED  # too few to call it
    s = ch.evaluate(_stats(**lagging, recent_delivered=9, recent_failed=0), NOW, TH, 100)                   # 100% of 9 recent
    assert s.level == ch.AMBER and any("recovering" in r for r in s.reasons)


def test_a_quiet_recovered_channel_does_not_fire_again():
    """The alert resolved 19:51 CT, then re-fired 23:35 CT: nothing was sent overnight, so the 3 h window was empty."""
    lagging = dict(sent=229, delivered=31, failed=126, unconfirmed=0, last_delivered_at=NOW - timedelta(hours=4))
    quiet = ch.evaluate(_stats(**lagging, last_failed_at=NOW - timedelta(hours=9)), NOW, TH, 100)
    assert quiet.level == ch.AMBER and any("recovering" in r for r in quiet.reasons)
    # a failure AFTER the last delivery is not recovery
    assert ch.evaluate(_stats(**lagging, last_failed_at=NOW - timedelta(hours=2)), NOW, TH, 100).level == ch.RED
    # a failure inside the recent window is not recovery either
    assert ch.evaluate(_stats(**lagging, recent_failed=1, last_failed_at=NOW - timedelta(hours=1)), NOW, TH, 100).level == ch.RED


def test_muted_channels_are_grey_and_never_red():
    s = ch.evaluate(_stats(last_delivered_at=NOW - timedelta(days=9), muted_reason="paused"), NOW, TH, 100)
    assert s.level == ch.GREY


def test_some_unconfirmed_is_amber_not_red_when_others_arrive():
    s = ch.evaluate(_stats(sent=40, delivered=30, failed=0, unconfirmed=10), NOW, TH, 100)
    assert s.level == ch.AMBER


# ───────────────────────── DB-backed (opt-in) ─────────────────────────

DB_URL = os.environ.get("WRONG_DATE_TEST_DATABASE_URL")
db = pytest.mark.skipif(not DB_URL, reason="set WRONG_DATE_TEST_DATABASE_URL to run")


class FakeGHL:
    def __init__(self, convs, msgs, email_status=None):
        self.convs, self.msgs, self.email_status = convs, msgs, email_status or {}
        self.calls = 0

    def search_conversations(self, **kw):
        return self.convs if kw.get("start_after_date") is None else []

    def get_conversation_messages(self, cid, limit=20):
        self.calls += 1
        return self.msgs.get(cid, [])

    def get_email_status(self, mid):
        return self.email_status.get(mid)


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    engine = create_engine(DB_URL)
    with Session(engine) as s:
        for t in ("channel_events", "channel_sync_state", "inbound_messages", "call_events", "scheduled_jobs", "alert_events"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("DELETE FROM audit_log WHERE action = 'channel_silence_check'"))
        s.execute(text("DELETE FROM app_config WHERE key LIKE 'channel_silence%' OR key LIKE 'delivery_%'"))
        s.commit()
        yield s
        s.rollback()
    engine.dispose()


@pytest.fixture()
def settings():
    return NS(ghl_conversations_api_key="x", alert_email_to="kes@example.test", alert_dedup_window_seconds=60,
              smtp_enabled=False)


def _conv(cid, contact, last):
    return {"id": cid, "contactId": contact, "lastMessageDate": _ms(last)}


def _msg(mid, typ, direction, status, at, contact="ct1", body="hi", meta=None):
    return {"id": mid, "messageType": typ, "direction": direction, "status": status, "dateAdded": _iso(at),
            "contactId": contact, "body": body, "meta": meta or {}}


def _sync(session, settings, ghl, now=NOW):
    from app.services import delivery_sync

    return delivery_sync.sync(session, settings, now, force=True, ghl=ghl)


def _count(session, sql, **p):
    from sqlalchemy import text

    return session.execute(text(sql), p).scalar()


@db
def test_sync_records_sms_email_deliveries_and_replies_once(session, settings):
    t = NOW - timedelta(minutes=30)
    ghl = FakeGHL(
        [_conv("c1", "ct1", t)],
        {"c1": [
            _msg("m1", "TYPE_SMS", "outbound", "delivered", t),
            _msg("m2", "TYPE_SMS", "outbound", "undelivered", t, meta={"error": "Error 30003 - Number unreachable"}),
            _msg("m3", "TYPE_EMAIL", "outbound", None, t, meta={"email": {"messageIds": ["e3"]}}),
            _msg("m4", "TYPE_SMS", "inbound", "delivered", t, body="STOP"),
            _msg("m5", "TYPE_CALL", "inbound", "completed", t),
            _msg("m6", "TYPE_CALL", "outbound", "completed", t),         # outbound calls come from call_events, not GHL
        ]},
        email_status={"e3": "opened"})
    from app.services import optout

    with patch.object(optout, "_ghl", return_value=NS(set_dnd=lambda *a, **k: {}, get_contact=lambda c: {"contact": {"id": c}},
                                                       search_contact_by_phone=lambda p: None)):
        r = _sync(session, settings, ghl)
    assert r["deliveries"] >= 3 and r["replies"] >= 2          # forward and history passes may both see the same conversation
    rows = dict(session.execute(__import__("sqlalchemy").text(
        "SELECT external_id, outcome FROM channel_events WHERE kind='delivery'")).fetchall())
    assert rows == {"m1": "delivered", "m2": "failed", "m3": "delivered"}
    assert "30003" in _count(session, "SELECT error FROM channel_events WHERE external_id='m2'")
    assert _count(session, "SELECT count(*) FROM channel_events WHERE kind='reply'") == 2
    # the reply landed in inbound_messages, so a STOP is now visible to Cora's safeguards
    assert _count(session, "SELECT body FROM inbound_messages WHERE external_id='m4'") == "STOP"
    _sync(session, settings, ghl)                                         # idempotent
    assert _count(session, "SELECT count(*) FROM channel_events") == 5
    assert _count(session, "SELECT count(*) FROM inbound_messages") == 1


@db
def test_pending_email_status_is_rechecked_until_final(session, settings):
    t = NOW - timedelta(minutes=30)
    msgs = {"c1": [_msg("m3", "TYPE_EMAIL", "outbound", None, t, meta={"email": {"messageIds": ["e3"]}})]}
    ghl = FakeGHL([_conv("c1", "ct1", t)], msgs, {"e3": "sent"})
    _sync(session, settings, ghl)
    assert _count(session, "SELECT outcome FROM channel_events WHERE external_id='m3'") == "pending"
    ghl.email_status["e3"] = "delivered"
    _sync(session, settings, ghl, NOW + timedelta(minutes=10))
    assert _count(session, "SELECT outcome FROM channel_events WHERE external_id='m3'") == "delivered"


@db
def test_sync_is_throttled_and_marks_backfill_done(session, settings):
    from app.services import delivery_sync

    ghl = FakeGHL([_conv("c1", "ct1", NOW - timedelta(hours=1))], {"c1": []})
    _sync(session, settings, ghl)
    assert delivery_sync._state(session)["backfill_done"] is True
    assert delivery_sync.sync(session, settings, NOW + timedelta(seconds=30), ghl=ghl) == {"skipped": "throttled"}
    assert delivery_sync.tracker_age_hours(session, NOW) >= 72


def _handoff(session, channel, contact, at):
    from app.services.channel_health import record_handoff

    record_handoff(session, channel, contact, "crm_job", at)
    session.commit()


def _delivery(session, channel, contact, at, outcome="delivered", x=None):
    from sqlalchemy import text

    session.execute(text("""INSERT INTO channel_events (id, kind, channel, contact_id, external_id, outcome, event_at, checked_at)
                            VALUES (:i,'delivery',:c,:ct,:x,:o,:a,:a)"""),
                    {"i": str(uuid.uuid4()), "c": channel, "ct": contact, "x": x or str(uuid.uuid4()), "o": outcome, "a": at})
    session.commit()


@db
def test_handoffs_match_deliveries_per_contact_and_unmatched_become_unconfirmed(session, settings):
    from app.services import channel_health as svc

    base = NOW - timedelta(hours=3)
    for i in range(4):
        _handoff(session, "sms", f"c{i}", base + timedelta(minutes=i))
    _delivery(session, "sms", "c0", base + timedelta(seconds=20))                  # delivered
    _delivery(session, "sms", "c1", base + timedelta(minutes=1, seconds=20), "failed")
    # c2: nothing at all (the dead-workflow signature) ; c3: nothing
    _handoff(session, "sms", "fresh", NOW - timedelta(minutes=3))                  # too new to call unconfirmed
    s = svc.channel_stats(session, settings, "sms", NOW)
    assert (s.sent, s.delivered, s.failed, s.unconfirmed) == (5, 1, 1, 2)
    assert s.last_delivered_at is not None and s.rate == 0.5


@db
def test_calls_are_judged_from_call_events_logged_after_the_call(session, settings):
    from sqlalchemy import text

    from app.services import channel_health as svc

    def launch(contact, mins_ago):
        at = NOW - timedelta(minutes=mins_ago)
        session.execute(text("""INSERT INTO scheduled_jobs (id, job_type, entity_type, entity_id, run_at, status, payload_json, version, created_at, updated_at)
                                VALUES (:i,'launch_outbound_call','lead',:c,:a,'completed',CAST(:p AS json),0,:a,:a)"""),
                        {"i": str(uuid.uuid4()), "c": contact, "a": at, "p": '{"contact_id": "%s"}' % contact})

    def log(contact, mins_ago, reason, dur):
        at = NOW - timedelta(minutes=mins_ago)
        session.execute(text("""INSERT INTO call_events (id, call_id, contact_id, direction, end_call_reason, duration_seconds, dedupe_key, created_at)
                                VALUES (:i,:i,:c,'outbound',:r,:d,:i,:a)"""),
                        {"i": str(uuid.uuid4()), "c": contact, "r": reason, "d": dur, "a": at})

    launch("a", 120)
    log("a", 105, "voicemail", 30)                               # delivered
    launch("b", 120)
    log("b", 105, "recovery_unresolved", 0)                      # failed
    launch("c", 120)                                             # old, no log -> unconfirmed
    launch("d", 10)                                              # log not due yet -> neither
    session.commit()
    s = svc.channel_stats(session, settings, "call", NOW)
    assert (s.sent, s.delivered, s.failed, s.unconfirmed) == (4, 1, 1, 1)
    assert svc.detail(session, "call", NOW)["items"][0]["state"] in ("failed", "not confirmed")


@db
def test_silence_check_alerts_once_copies_ali_and_resolves(session, settings):
    from app.services import channel_health as svc

    _delivery(session, "email", "x", NOW - timedelta(hours=1))
    _delivery(session, "sms", "x", NOW - timedelta(hours=70))                      # SMS silent 70 h
    from sqlalchemy import text

    session.execute(text("""INSERT INTO channel_sync_state (key, value) VALUES ('delivery_sync', CAST(:v AS jsonb))"""),
                    {"v": '{"first_sync_at": "2026-09-20T00:00:00+00:00", "backfill_done": true, "backfill_hours": 72}'})
    session.commit()
    sent = []
    with patch("app.services.alerting._smtp_send", lambda s, to, subj, body, log_label, cc_addrs=None, extra_headers=None: sent.append((to, subj, cc_addrs))):
        levels = svc.run_silence_check(session, settings, NOW, force=True)
        session.commit()
        assert levels["email"] == ch.GREEN and levels["sms"] == ch.RED
        svc.run_silence_check(session, settings, NOW + timedelta(hours=1), force=True)   # still down: no 2nd email
        session.commit()
        _delivery(session, "sms", "x", NOW + timedelta(hours=2))
        svc.run_silence_check(session, settings, NOW + timedelta(hours=2, minutes=5), force=True)
        session.commit()
    sms_mails = [m for m in sent if "SMS" in m[1]]
    assert [("CRITICAL" in m[1]) for m in sms_mails] == [True, False] and "RESOLVED" in sms_mails[1][1]
    assert all(m[2] == ["ali@colaberry.com"] and m[0] == ["kes@example.test"] for m in sms_mails)


@db
def test_silence_check_runs_at_most_hourly_and_muting_silences_a_channel(session, settings):
    from sqlalchemy import text

    from app.services import channel_health as svc

    session.execute(text("INSERT INTO channel_sync_state (key, value) VALUES ('delivery_sync', CAST(:v AS jsonb))"),
                    {"v": '{"first_sync_at": "2026-09-20T00:00:00+00:00", "backfill_done": true, "backfill_hours": 72}'})
    session.execute(text("INSERT INTO app_config (key, value, updated_by) VALUES ('channel_silence_muted','sms,email,call','t') "
                         "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value"))
    session.commit()
    with patch("app.services.alerting._smtp_send") as mail:
        first = svc.run_silence_check(session, settings, NOW, force=True)
        session.commit()
        assert set(first.values()) == {ch.GREY} and not mail.called
        assert svc.run_silence_check(session, settings, NOW + timedelta(minutes=10)) == {}      # hourly throttle
    session.execute(text("DELETE FROM app_config WHERE key='channel_silence_muted'"))
    session.commit()


@db
def test_fresh_deliveries_are_recorded_even_while_the_history_load_is_unfinished(session, settings, monkeypatch):
    from app.services import delivery_sync

    monkeypatch.setattr(delivery_sync, "RUN_BUDGET_SECONDS", 0.0)                 # no time left for the history load this run
    t = NOW - timedelta(minutes=5)
    ghl = FakeGHL([_conv("c1", "ct1", t)], {"c1": [_msg("fresh", "TYPE_SMS", "outbound", "delivered", t)]})
    r = _sync(session, settings, ghl)
    assert r["deliveries"] == 1
    assert _count(session, "SELECT outcome FROM channel_events WHERE external_id='fresh'") == "delivered"
    assert not delivery_sync._state(session).get("backfill_done")                # history load still pending


def test_detail_adds_phone_and_email_for_ghl_lookups():
    from app.services.channel_health import _enrich_contacts

    class G:
        def get_contact(self, cid):
            return {"contact": {"phone": "+15551230000", "email": "lead@example.test"}} if cid == "ghl-id-1" else {}

    items = [{"contact_id": "ghl-id-1"}, {"contact_id": "+15559990000"}, {"contact_id": "unknown"}]
    _enrich_contacts(items, G())
    assert (items[0]["phone"], items[0]["email"]) == ("+15551230000", "lead@example.test")
    assert (items[1]["phone"], items[1]["email"]) == ("+15559990000", "")          # already a phone number
    assert (items[2]["phone"], items[2]["email"]) == ("", "")
    items2 = [{"contact_id": "x"}]
    _enrich_contacts(items2, None)                                                 # no client: ids only, no crash
    assert items2[0]["email"] == ""


@db
def test_forward_pass_that_cannot_finish_resumes_next_run_and_only_then_moves_the_watermark(session, settings, monkeypatch):
    from app.services import delivery_sync

    t = NOW - timedelta(minutes=5)
    ghl = FakeGHL([_conv("c1", "ct1", t)], {"c1": [_msg("m-resume", "TYPE_SMS", "outbound", "delivered", t)]})
    monkeypatch.setattr(delivery_sync, "RUN_BUDGET_SECONDS", 0.0)                # out of time after the first page
    _sync(session, settings, ghl)
    st = delivery_sync._state(session)
    assert st["fwd_resume"] and st["fwd_resume"]["cursor"]                       # resumable
    assert _count(session, "SELECT count(*) FROM channel_events WHERE external_id='m-resume'") == 1   # page not abandoned
    first_watermark = st.get("watermark")
    monkeypatch.setattr(delivery_sync, "RUN_BUDGET_SECONDS", 24.0)
    _sync(session, settings, ghl, NOW + timedelta(minutes=3))
    st2 = delivery_sync._state(session)
    assert st2["fwd_resume"] is None and st2["watermark"] != first_watermark     # finished: watermark advanced


def test_rate_limiter_spaces_calls_across_threads():
    import time
    from concurrent.futures import ThreadPoolExecutor

    from app.services.delivery_sync import _RateLimiter

    lim = _RateLimiter(20.0)                    # one call per 50 ms
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: lim.wait(), range(10)))
    assert time.monotonic() - started >= 0.40   # 10 calls need >= 9 gaps of 50 ms


# ───────────── leads with no email address in GHL are not delivery failures ─────────────

def test_tally_keeps_no_address_out_of_sent_and_unconfirmed():
    from app.services.channel_health import _tally

    old = NOW - timedelta(hours=2)
    rows = [(old, ch.DELIVERED, "a"), (old, None, "b"), (old, ch.NO_ADDRESS, "c"), (old, ch.NO_ADDRESS, "d")]
    t = _tally(rows, NOW, 15)
    assert (t["sent"], t["delivered"], t["unconfirmed"], t["no_address"]) == (2, 1, 1, 2)


class _ContactsGHL:
    def __init__(self, emails):
        self.emails = emails

    def search_contact_by_phone(self, phone):
        return None

    def get_contact(self, cid):
        return {"contact": {"id": cid, "email": self.emails.get(cid, "")}}


@db
def test_unconfirmed_email_to_a_lead_with_no_address_is_counted_separately(session, settings):
    from app.services import channel_health as svc

    base = NOW - timedelta(hours=3)
    for i, c in enumerate(["noemail1", "noemail2", "hasemail", "okmail"]):
        _handoff(session, "email", c, base + timedelta(minutes=i))
    _delivery(session, "email", "okmail", base + timedelta(minutes=3, seconds=30))     # delivered normally
    before = svc.channel_stats(session, settings, "email", NOW)
    assert (before.sent, before.delivered, before.unconfirmed, before.no_address) == (4, 1, 3, 0)

    out = svc.mark_no_address(session, _ContactsGHL({"hasemail": "x@example.test", "okmail": "y@example.test"}), NOW)
    session.commit()
    assert out["no_address"] == 2 and out["checked"] == 3                    # okmail already delivered: not looked up
    after = svc.channel_stats(session, settings, "email", NOW)
    assert (after.sent, after.delivered, after.unconfirmed, after.no_address) == (2, 1, 1, 2)
    assert svc.mark_no_address(session, _ContactsGHL({}), NOW)["checked"] == 0      # each contact is looked up once
    states = {i["contact_id"]: i["state"] for i in svc.detail(session, "email", NOW)["items"]}
    assert states["noemail1"] == "no email on file" and states["hasemail"] == "not confirmed"


@db
def test_no_address_hand_offs_alone_never_raise_a_delivery_alert(session, settings):
    from app.services import channel_health as svc

    base = NOW - timedelta(hours=3)
    for i in range(30):
        _handoff(session, "email", f"n{i}", base + timedelta(minutes=i))
    _delivery(session, "email", "other", base, "delivered")
    svc.mark_no_address(session, _ContactsGHL({}), NOW, max_lookups=50)
    session.commit()
    s = svc.channel_stats(session, settings, "email", NOW)
    assert s.sent == 0 and s.no_address == 30 and s.level != ch.RED


def test_health_alert_carries_hidden_headers_and_a_fixed_subject_without_the_word_test():
    from email import message_from_string
    from types import SimpleNamespace

    from app.services import alerting
    from app.services.channel_health import alert_headers

    sent = {}

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, *a): pass
        def sendmail(self, frm, to, raw): sent.update(frm=frm, to=to, raw=raw)

    st = SimpleNamespace(smtp_enabled=True, alert_email_from="kes@example.test", smtp_host="h", smtp_port=25,
                         smtp_use_tls=False, smtp_username="", smtp_password="")
    with patch("app.services.alerting.smtplib.SMTP", FakeSMTP):
        alerting._smtp_send(st, ["to@example.test"], "[CRITICAL] Cora: SMS has gone quiet", "body", "x",
                            cc_addrs=["cc@example.test"], extra_headers=alert_headers("sms", "active"))
    m = message_from_string(sent["raw"])
    assert m["X-Cora-Alert"] == "health" and m["X-Cora-Alert-Channel"] == "sms" and m["X-Cora-Alert-State"] == "active"
    assert m["X-Priority"] == "1" and "cc@example.test" in sent["to"]
    assert "test" not in m["Subject"].lower()
    assert alert_headers("email", "resolved")["X-Cora-Alert-State"] == "resolved"


def test_alert_subjects_have_fixed_shapes():
    from app.services.channel_health import alert_subject

    assert alert_subject("sms", "active") == "[CRITICAL] Cora: SMS has gone quiet"
    assert alert_subject("email", "active") == "[CRITICAL] Cora: Email has gone quiet"
    assert alert_subject("call", "active") == "[CRITICAL] Cora: Calls have gone quiet"
    assert alert_subject("call", "resolved") == "[RESOLVED] Cora: Calls are delivering again"
    assert alert_subject("sms", "resolved") == "[RESOLVED] Cora: SMS is delivering again"


def test_system_alert_headers_and_drill_shapes():
    from app.services.alert_drill import DRILL_LINE, build_drill
    from app.services.alerting import system_alert_headers

    h = system_alert_headers("queue_lag", "critical", "active")
    assert h["X-Cora-Alert"] == "system" and h["X-Cora-Alert-Type"] == "queue_lag" and h["X-Priority"] == "1"
    assert system_alert_headers("queue_lag", "warning", "resolved")["X-Priority"] == "3"

    subj, body, hdr = build_drill("health", "call")
    assert subj == "[CRITICAL] Cora: Calls have gone quiet"
    assert hdr["X-Cora-Alert"] == "health" and hdr["X-Cora-Alert-Drill"] == "true" and body.startswith(DRILL_LINE)
    subj, body, hdr = build_drill("system")
    assert subj.startswith("[CRITICAL] Cora Alert: ") and hdr["X-Cora-Alert"] == "system" and hdr["X-Cora-Alert-Drill"] == "true"
    assert "test" not in subj.lower() and "test" not in body.lower()
    import pytest as _pt
    with _pt.raises(ValueError):
        build_drill("bogus")


@db
def test_content_flags_are_recorded_once_and_raise_a_single_alert_then_resolve(session, settings):
    from sqlalchemy import text

    from app.services import channel_health as svc
    from app.services import delivery_sync as ds

    sent = []
    msg = {"id": "m1", "body": "Our program has a 71% employment rate", "source": "app"}
    ds._flag_content(session, settings, msg, "sms", "ct1", NOW - timedelta(minutes=30), NOW)
    ds._flag_content(session, settings, msg, "sms", "ct1", NOW - timedelta(minutes=30), NOW)        # same message again
    ds._flag_content(session, settings, {"id": "m2", "body": "Hello there", "source": "app"}, "sms", "ct2", NOW, NOW)
    session.commit()
    assert session.execute(text("SELECT count(*) FROM channel_events WHERE kind='content_flag'")).scalar() == 1
    def _send(**kw):
        sent.append(kw["alert_type"])
        bodies.append(kw["message"])

    bodies = []
    with patch("app.services.alerting._send_alert_email", _send),             patch.object(svc, "_lead_line", lambda st, cid: f"Jo Lead, phone +15551230000, email jo@x.com, contact {cid}"):
        assert svc.run_content_flag_check(session, settings, NOW) == 1
        assert svc.run_content_flag_check(session, settings, NOW) == 1                            # still one alert, not two
        session.commit()
        assert sent == ["ghl_content_flag"]
        assert "+15551230000" in bodies[0] and "jo@x.com" in bodies[0] and "m1" in bodies[0]      # who was messaged
        session.execute(text("UPDATE alert_events SET status='acknowledged', resolved_at=:n"), {"n": NOW})
        session.commit()
        assert svc.run_content_flag_check(session, settings, NOW) == 1                            # acknowledged: NOT re-alerted
        session.commit()
        assert sent == ["ghl_content_flag"]
        ds._flag_content(session, settings, {"id": "m3", "body": "71% employment rate", "source": "app"}, "sms", "ct3", NOW, NOW)
        session.commit()
        svc.run_content_flag_check(session, settings, NOW)                                        # a NEW message does alert
        session.commit()
        assert sent == ["ghl_content_flag", "ghl_content_flag"]
        session.execute(text("UPDATE alert_events SET status='acknowledged' WHERE status='active'"))
        session.commit()
        assert svc.run_content_flag_check(session, settings, NOW + timedelta(hours=25)) == 0      # window passed, nothing active
        session.commit()
    assert session.execute(text("SELECT count(*) FROM alert_events WHERE status='active'")).scalar() == 0


def test_weekend_does_not_count_as_call_silence():
    from datetime import datetime, timezone

    friday_evening = datetime(2026, 10, 3, 0, 35, tzinfo=timezone.utc)        # Fri Oct 2, 7:35 PM CDT
    monday_8am = datetime(2026, 10, 5, 13, 1, tzinfo=timezone.utc)            # Mon Oct 5, 8:01 AM CDT
    weekdays = {0, 1, 2, 3, 4}
    h = ch.active_day_hours(friday_evening, monday_8am, weekdays, "America/Chicago")
    assert 12 < h < 14                                                       # 4.4 h of Friday + 8 h of Monday
    s = _stats(last_delivered_at=friday_evening)
    assert ch.evaluate(s, monday_8am, TH, 100, silent_hours=h).level == ch.GREEN
    s = _stats(last_delivered_at=friday_evening)
    assert ch.evaluate(s, monday_8am, TH, 100).level == ch.RED                 # without the weekday rule it was the false alarm


def test_a_real_weekday_outage_still_counts_as_call_silence():
    from datetime import datetime, timezone

    last = datetime(2026, 10, 5, 13, 0, tzinfo=timezone.utc)                  # Mon
    now = datetime(2026, 10, 8, 3, 0, tzinfo=timezone.utc)                    # Wed night: 2.4 weekdays later
    h = ch.active_day_hours(last, now, {0, 1, 2, 3, 4}, "America/Chicago")
    assert h > 58
    assert ch.evaluate(_stats(last_delivered_at=last), now, TH, 100, silent_hours=h + 3).level == ch.RED


# ── one bad row must never cost the replies of a whole pass (2026-12-04) ─────

def test_every_audit_kind_fits_the_column():
    import re
    from pathlib import Path

    from app.services import delivery_sync

    kinds = set(re.findall(r'kind="([a-z_]+)"', Path(delivery_sync.__file__).read_text(encoding="utf-8"))) | {delivery_sync.INTERNAL_KIND}
    assert kinds and all(len(k) <= 12 for k in kinds), kinds           # channel_events.kind is varchar(12)


@db
@pytest.mark.parametrize("swallowed", [False, True])
def test_a_failing_conversation_does_not_undo_the_others(session, settings, swallowed):
    from sqlalchemy import text

    from app.services import delivery_sync

    t = NOW - timedelta(minutes=20)
    ghl = FakeGHL([_conv("c1", "good1", t), _conv("c2", "bad", t - timedelta(minutes=1)), _conv("c3", "good2", t - timedelta(minutes=2))],
                  {c: [_msg("m-" + c, "TYPE_SMS", "inbound", "delivered", t, contact=who, body="hello there")]
                   for c, who in (("c1", "good1"), ("c2", "bad"), ("c3", "good2"))})
    real = delivery_sync._flag_opt_out_answers

    def boom(s, st, conv, msgs, now):
        if conv["id"] != "c2":
            return real(s, st, conv, msgs, now)
        if not swallowed:
            s.execute(text("SELECT * FROM no_such_table"))
        try:                                         # an audit insert that is refused and logged, as in production
            delivery_sync._upsert_event(s, kind="far_too_long_for_the_column", channel="sms", contact_id="bad", external_id="x",
                                        status_raw=None, outcome=None, error=None, event_at=now, now=now)
        except Exception:
            pass

    with patch.object(delivery_sync, "_flag_opt_out_answers", boom):
        r = _sync(session, settings, ghl)
    stored = {x for (x,) in session.execute(text("SELECT external_id FROM inbound_messages"))}
    assert {"m-c1", "m-c3"} <= stored and ("m-c2" in stored) is swallowed
    assert (r["errors"] > 0) is (not swallowed)
    mark = delivery_sync._parse_ts(delivery_sync._state(session)["watermark"])
    assert (mark <= NOW - timedelta(hours=delivery_sync.ERROR_RETRY_HOURS)) is (not swallowed)
