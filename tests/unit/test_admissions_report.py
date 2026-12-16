"""spec/59: admissions call & appointment report - comment wording, comment-to-call linking, one outcome per call,
periods, KPIs, failed-call follow-up, appointments, CSV, storing fields from GHL conversations, routes."""
from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core import admissions_report as ar

UTC = timezone.utc
T0 = datetime(2026, 12, 15, 16, 0, tzinfo=UTC)
ROSE = "0swBv9tBNeXeYXPYFBSx"


# ── comment wording ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("OH invite sent. LVM.", "lvm"),
    ("LVM. OH invite sent.", "lvm"),
    ("2nd call attempt - LVM.", "lvm"),
    ("Left a voicemail about the open house", "lvm"),
    ("OH invite sent. MBF.", "mbf"),
    ("Mailbox is full", "mbf"),
    ("OH invite sent. MB not set up.", "vm_not_setup"),
    ("Voicemail not set up", "vm_not_setup"),
    ("Call failed to connect.", "failed"),
    ("Number not in service", "failed"),
    ("OH invite sent. Connected call. He said he's not interested.", "connected"),
    ("Returning a call - Connected call. Answered questions", "connected"),
    ("Spoke with her about the class", "connected"),
    ("OH invite sent. It rings but no answer.", "no_answer"),
    ("Line was busy", "busy"),
    ('<p style="margin: 0px;">LVM.</p>', "lvm"),
    ("OH invite sent.", None),
    ("NOT A LEAD.", None),
    ("DnD enabled by customer for SMS, Email", None),
    ("", None),
    (None, None),
])
def test_comment_outcome(text, expected):
    assert ar.comment_outcome(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("Connected call. She enrolled today", "enrolled"),
    ("Connected call. He said he's not interested.", "not_interested"),
    ("NOT A LEAD.", "not_interested"),
    ("Connected call. He requested to reschedule", "follow_up"),
    ("Connected call. She is not sure yet, will think about it", "unsure"),
    ("OH invite sent. LVM.", None),
])
def test_comment_disposition(text, expected):
    assert ar.comment_disposition(text) == expected


def test_failure_reason_from_comment_or_not_recorded():
    assert ar.failure_reason("Call failed, number disconnected") == "Disconnected / not in service"
    assert ar.failure_reason("Wrong number") == "Invalid or wrong number"
    assert ar.failure_reason("Call failed to connect.") == ar.FAILURE_NOT_RECORDED
    assert ar.failure_reason(None) == ar.FAILURE_NOT_RECORDED


def test_clean_comment_strips_html_and_entities():
    assert ar.clean_comment('<p>OH&nbsp;invite <b>sent</b>.</p>') == "OH invite sent ."


# ── linking comments to calls ─────────────────────────────────────────────────

def _call(cid, user, minutes):
    return {"id": cid, "user_id": user, "time": T0 + timedelta(minutes=minutes)}


def _comment(user, minutes, body):
    return {"user_id": user, "time": T0 + timedelta(minutes=minutes), "body": body}


def test_comment_goes_to_latest_earlier_call_by_same_user():
    calls = [_call("a", ROSE, 0), _call("b", ROSE, 10), _call("c", "other", 11)]
    got = ar.link_comments(calls, [_comment(ROSE, 11, "LVM."), _comment(ROSE, 0.5, "MBF.")])
    assert got["b"].text == "LVM." and got["a"].text == "MBF." and "c" not in got


def test_comment_window_and_cora_comments_ignored():
    calls = [_call("a", ROSE, 0)]
    assert ar.link_comments(calls, [_comment(ROSE, 31, "LVM.")]) == {}
    assert ar.link_comments(calls, [_comment(None, 1, "Transcript (call x) bot: hi")]) == {}
    assert ar.link_comments(calls, [_comment(ROSE, -1.5, "LVM.")])["a"].text == "LVM."  # clock skew
    assert ar.link_comments(calls, [_comment(ROSE, -3, "LVM.")]) == {}


def test_several_comments_on_one_call_are_joined_in_order():
    got = ar.link_comments([_call("a", ROSE, 0)], [_comment(ROSE, 3, "LVM."), _comment(ROSE, 1, "OH invite sent.")])
    assert got["a"].text == "OH invite sent. | LVM." and got["a"].at == T0 + timedelta(minutes=1)


# ── one outcome per call ──────────────────────────────────────────────────────

def _row(**kw):
    base = {"direction": "outbound", "ghl_call_status": "completed", "ghl_sub_type": None, "rep_user_id": ROSE,
            "duration_seconds": 45, "answered_by_human": None, "staff_note": None, "call_connected": True}
    return base | kw


@pytest.mark.parametrize("kw,expected", [
    ({"ghl_call_status": "busy", "staff_note": "LVM."}, ("busy", "ghl")),              # GHL's record beats the comment
    ({"ghl_call_status": "failed"}, ("failed", "ghl")),
    ({"ghl_call_status": "no-answer"}, ("no_answer", "ghl")),
    ({"ghl_call_status": "canceled"}, ("no_answer", "ghl")),
    ({"staff_note": "OH invite sent. LVM.", "answered_by_human": True}, ("lvm", "comment")),  # comment beats the judge
    ({"staff_note": "OH invite sent. MBF."}, ("mbf", "comment")),
    ({"answered_by_human": True}, ("connected", "judge")),
    ({"answered_by_human": False}, ("voicemail", "judge")),
    ({"rep_user_id": None, "ghl_sub_type": "VOICE_AI", "answered_by_human": False}, ("voicemail", "judge")),
    ({"duration_seconds": 8, "call_connected": False}, ("short_unclear", "ghl")),
    ({"ghl_call_status": None, "call_connected": False, "duration_seconds": 0}, ("unknown", "none")),
    ({"direction": "inbound", "duration_seconds": 60}, ("answered", "ghl")),
    ({"direction": "inbound", "ghl_call_status": "no-answer", "rep_user_id": None}, ("missed", "ghl")),
    ({"direction": "inbound", "ghl_call_status": "completed", "duration_seconds": 5}, ("missed", "ghl")),
])
def test_call_outcome_rules(kw, expected):
    assert ar.call_outcome(_row(**kw)) == expected


def test_voicemail_never_counts_as_connected():
    assert ar.call_outcome(_row(staff_note="LVM.", answered_by_human=True))[0] != "connected"


def test_who_called():
    assert ar.who_called({"rep_user_id": ROSE}) == "staff"
    assert ar.who_called({"ghl_sub_type": "VOICE_AI", "direction": "inbound"}) == "ai"
    assert ar.who_called({"direction": "outbound"}) == "ai"
    assert ar.who_called({"direction": "inbound"}) == "none"


# ── periods ───────────────────────────────────────────────────────────────────

def test_week_runs_wednesday_to_tuesday():
    assert ar.period_range("week", date(2026, 12, 16)) == (date(2026, 12, 16), date(2026, 12, 22))  # a Wednesday
    assert ar.period_range("week", date(2026, 12, 15)) == (date(2026, 12, 9), date(2026, 12, 15))   # a Tuesday
    assert ar.previous_range(date(2026, 12, 16), date(2026, 12, 22), "week") == (date(2026, 12, 9), date(2026, 12, 15))


def test_month_year_day_and_previous():
    assert ar.period_range("month", date(2026, 2, 10)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert ar.previous_range(date(2026, 3, 1), date(2026, 3, 31), "month") == (date(2026, 2, 1), date(2026, 2, 28))
    assert ar.period_range("year", date(2026, 5, 5)) == (date(2026, 1, 1), date(2026, 12, 31))
    assert ar.previous_range(date(2026, 1, 1), date(2026, 12, 31), "year") == (date(2025, 1, 1), date(2025, 12, 31))
    assert ar.period_range("day", date(2026, 5, 5)) == (date(2026, 5, 5), date(2026, 5, 5))


def test_central_day_boundaries():
    lo, hi = ar.utc_bounds(date(2026, 12, 16), date(2026, 12, 16))
    assert lo == datetime(2026, 12, 16, 6, 0, tzinfo=UTC) and hi == datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    assert ar.central_date(datetime(2026, 12, 17, 5, 59, tzinfo=UTC)) == date(2026, 12, 16)


# ── KPIs ─────────────────────────────────────────────────────────────────────

NAMES = {ROSE: "Roselen Flores"}


def _e(minutes=0, contact="c1", first=None, **kw):
    r = _row(**kw) | {"id": str(uuid.uuid4()), "call_time": T0 + timedelta(minutes=minutes), "ghl_contact_id": contact,
                      "lead_name": "Lead"}
    return ar.enrich_call(r, NAMES, first)


def test_call_kpis_rates():
    calls = [
        _e(answered_by_human=True),                                       # connected (staff)
        _e(staff_note="LVM."),                                            # lvm
        _e(rep_user_id=None, ghl_sub_type="VOICE_AI", answered_by_human=False),  # AI voicemail
        _e(ghl_call_status="failed"),
        _e(direction="inbound", duration_seconds=60, contact="n1", first={"n1": T0}),           # first-time, staff
        _e(direction="inbound", ghl_call_status="no-answer", rep_user_id=None, contact="n2",
           first={"n2": T0 - timedelta(days=3)}),                                                # returning, missed
    ]
    k = ar.call_kpis(calls, days=1)
    assert k["calls_placed"] == 4 and k["calls_received"] == 2 and k["ai_calls"] == 1 and k["staff_calls"] == 3
    assert k["connect_rate"] == 0.25 and k["voicemail_reach"] == 0.5
    assert k["inbound_answer_rate"] == 0.5 and k["first_time_callers"] == 1 and k["first_time_answer_rate"] == 1.0
    assert k["failed"] == 1 and k["comments_linked"] == 1


def test_filters_combine():
    calls = [_e(rep_user_id=None, ghl_sub_type="VOICE_AI", ghl_call_status="failed"), _e(ghl_call_status="failed"),
             _e(answered_by_human=True)]
    f = ar.CallFilters(direction="outbound", who="ai", outcome="failed")
    assert len([c for c in calls if f.keep(c)]) == 1
    assert len([c for c in calls if ar.CallFilters(who=ROSE).keep(c)]) == 2


def test_failed_calls_follow_up_and_recovery():
    f1 = _e(0, contact="x", ghl_call_status="failed", staff_note="Call failed, number disconnected")
    later = [_e(60, contact="x", staff_note="LVM."), _e(120, contact="x", answered_by_human=True)]
    out = ar.failed_calls([f1], later)
    row = out["rows"][0]
    assert row["later_attempts"] == 2 and row["recovered"] and row["latest_outcome"] == "Connected"
    assert row["reason"] == "Disconnected / not in service" and out["recovery_rate"] == 1.0


def test_report_includes_previous_period_and_daily_series():
    rep = ar.build_call_report([_e(answered_by_human=True)], [_e(staff_note="LVM."), _e(staff_note="LVM.")], [],
                               date(2026, 12, 15), date(2026, 12, 15), ar.CallFilters())
    assert rep["kpis"]["calls_placed"] == 1 and rep["previous_kpis"]["calls_placed"] == 2
    lvm = next(o for o in rep["outcomes"] if o["outcome"] == "lvm")
    assert lvm["count"] == 0 and lvm["previous"] == 2
    assert rep["daily"] == [{"date": "2026-12-15", "outbound_ai": 0, "outbound_staff": 1, "inbound": 0, "failed": 0}]
    assert rep["calls"][0]["outcome_label"] == "Connected"


# ── appointments ─────────────────────────────────────────────────────────────

def _appt(status, added, start, **kw):
    return {"id": str(uuid.uuid4()), "title": "Call with Lead", "status": status, "advisor": "Roselen Flores",
            "advisor_id": ROSE, "date_added": added, "start": start, "deleted": False, "calendar": "Admissions"} | kw


def test_appointment_kpis_booked_vs_held_and_show_rate():
    wk_s, wk_e = date(2026, 12, 9), date(2026, 12, 15)
    inside = datetime(2026, 12, 10, 18, tzinfo=UTC)
    appts = [
        _appt("showed", inside - timedelta(days=10), inside),            # held, booked earlier
        _appt("noshow", inside - timedelta(days=2), inside),              # held
        _appt("noshow", inside, inside + timedelta(hours=1)),             # booked and held
        _appt("confirmed", inside, datetime(2026, 12, 20, 16, tzinfo=UTC)),  # booked, future
        _appt("cancelled", inside, inside, deleted=True),                 # deleted: ignored
    ]
    k = ar.appointment_kpis(appts, wk_s, wk_e, outbound_calls=30)
    assert k["booked"]["total"] == 2 and k["held"]["total"] == 3
    assert k["held"]["showed"] == 1 and k["held"]["noshow"] == 2 and k["show_rate"] == round(1 / 3, 4)
    assert len(k["future"]) == 1 and k["calls_per_booked"] == 15.0


def test_ghl_time_parsing():
    assert ar.parse_ghl_time("2026-12-07T10:30:00-06:00") == datetime(2026, 12, 7, 16, 30, tzinfo=UTC)
    assert ar.parse_ghl_time("2026-12-02T23:57:51.000Z") == datetime(2026, 12, 2, 23, 57, 51, tzinfo=UTC)
    assert ar.parse_ghl_time("2026-12-07 10:30:00").utcoffset() == timedelta(hours=-6)   # no offset = Central
    assert ar.parse_ghl_time(1797453756000).tzinfo is not None and ar.parse_ghl_time(None) is None


def test_advisor_update_prefers_appointment_note_then_advisor_comment():
    start = datetime(2026, 12, 10, 18, tzinfo=UTC)
    notes = [{"body": "<p>Showed, wants the January cohort</p>"}]
    comments = [{"user_id": ROSE, "time": start + timedelta(hours=1), "body": "Connected call. Will enroll"},
                {"user_id": "other", "time": start + timedelta(minutes=5), "body": "x"}]
    assert ar.advisor_update(start, ROSE, notes, comments) == ("Showed, wants the January cohort", "appointment note")
    assert ar.advisor_update(start, ROSE, [], comments) == ("Connected call. Will enroll", "advisor comment")
    assert ar.advisor_update(start, ROSE, [], [c | {"time": start + timedelta(hours=50)} for c in comments]) == ("", "")


# ── storing fields from a GHL conversation ───────────────────────────────────

@pytest.fixture
def db():
    from app.models.staff_call_quality import StaffCallQuality

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    StaffCallQuality.__table__.create(engine)
    with Session(engine) as s:
        yield s


def _stored(db, mid, minutes, user=ROSE):
    from app.models.staff_call_quality import StaffCallQuality

    db.add(StaffCallQuality(id=str(uuid.uuid4()), ghl_message_id=mid, ghl_conversation_id="conv", ghl_contact_id="c1",
                            rep_user_id=user, call_time=T0 + timedelta(minutes=minutes), direction="outbound",
                            call_connected=False))
    db.commit()


def _msg(mid, minutes, kind="TYPE_CALL", user=ROSE, status="completed", body="", sub=None):
    m = {"id": mid, "messageType": kind, "userId": user, "dateAdded": (T0 + timedelta(minutes=minutes)).isoformat(),
         "body": body, "meta": {"call": {"status": status, "duration": 30}}}
    if sub:
        m["subType"] = sub
    return m


def test_apply_conversation_sets_status_and_links_comment_idempotently(db):
    from app.models.staff_call_quality import StaffCallQuality
    from app.services.admissions_report import apply_conversation

    _stored(db, "m1", 0)
    _stored(db, "m2", 5, user=None)
    msgs = [_msg("m1", 0), _msg("m2", 5, user=None, status="voicemail", sub="VOICE_AI"),
            _msg("n1", 1, kind="TYPE_INTERNAL_COMMENT", body="OH invite sent. LVM."),
            _msg("n2", 6, kind="TYPE_INTERNAL_COMMENT", user=None, body="Transcript (call x) bot: hi")]
    assert apply_conversation(db, "conv", msgs) == {"status": 2, "comments": 1}
    db.commit()
    r1 = db.query(StaffCallQuality).filter_by(ghl_message_id="m1").one()
    r2 = db.query(StaffCallQuality).filter_by(ghl_message_id="m2").one()
    assert r1.ghl_call_status == "completed" and r1.staff_note == "OH invite sent. LVM." and r1.staff_note_user_id == ROSE
    assert r2.ghl_call_status == "voicemail" and r2.ghl_sub_type == "VOICE_AI" and r2.staff_note is None
    assert apply_conversation(db, "conv", msgs) == {"status": 0, "comments": 0}


def test_apply_conversation_ignores_calls_not_stored(db):
    from app.services.admissions_report import apply_conversation

    assert apply_conversation(db, "conv", [_msg("zz", 0)]) == {"status": 0, "comments": 0}
    assert apply_conversation(db, "conv", []) == {"status": 0, "comments": 0}


# ── CSV ──────────────────────────────────────────────────────────────────────

def test_csv_has_the_documented_columns_and_quotes_comments():
    from app.services.admissions_report import to_csv

    row = ar.call_row_out(_e(staff_note='Connected call. He said "maybe", call back'))
    text_ = to_csv([row], ar.CALL_CSV_COLUMNS)
    parsed = list(csv.DictReader(io.StringIO(text_)))
    assert tuple(parsed[0].keys()) == ar.CALL_CSV_COLUMNS
    assert parsed[0]["comment"] == 'Connected call. He said "maybe", call back' and parsed[0]["outcome_label"] == "Connected"


# ── routes ───────────────────────────────────────────────────────────────────

def test_report_routes_exist_and_are_open_to_viewers():
    from app.api import access
    from app.api.routes.dashboard_v2 import router

    paths = {r.path for r in router.routes}
    for p in ("/dashboard/admissions-report", "/dashboard/admissions-report/calls.csv",
              "/dashboard/admissions-report/appointments.csv"):
        assert p in paths and access.viewer_may("GET", p)
    assert not access.viewer_may("POST", "/dashboard/admissions-report")


def test_report_route_end_to_end_with_fake_data():
    from fastapi.testclient import TestClient

    from app.api.access import Principal
    from app.api.dashboard_main import create_app
    from app.api.deps import require_dashboard_access
    from app.db import get_db

    app = create_app()
    app.dependency_overrides[require_dashboard_access] = lambda: Principal("Taiwo", "viewer")
    app.dependency_overrides[get_db] = lambda: SimpleNamespace()
    calls = [_e(answered_by_human=True), _e(staff_note="LVM.")]
    with patch("app.services.admissions_report.staff_directory", return_value=[]), \
         patch("app.services.admissions_report.load_calls", return_value=calls), \
         patch("app.services.admissions_report.load_later_calls", return_value=[]), \
         patch("app.services.admissions_report.fetch_appointments", side_effect=RuntimeError("no GHL")), \
         patch("app.adapters.ghl.GHLClient"):
        c = TestClient(app)
        r = c.get("/dashboard/admissions-report", params={"period": "week", "date": "2026-12-16"})
        assert r.status_code == 200
        body = r.json()
        assert body["period"]["start"] == "2026-12-16" and body["period"]["end"] == "2026-12-22"
        assert body["kpis"]["calls_placed"] == 2 and body["appointment_error"]
        csv_r = c.get("/dashboard/admissions-report/calls.csv", params={"period": "week", "outcome": "lvm"})
        assert csv_r.status_code == 200 and "attachment" in csv_r.headers["content-disposition"]
        assert csv_r.text.lstrip("﻿").splitlines()[0].startswith("date,time,lead_name")
        assert len(csv_r.text.strip().splitlines()) == 2
        assert c.get("/dashboard/admissions-report", params={"period": "custom"}).status_code == 422


# ── Cora's own result for AI agent calls ─────────────────────────────────────

def test_match_cora_results_exact_for_unanswered_and_nearest_for_connected():
    rows = [
        {"ghl_message_id": "m1", "ghl_contact_id": "c1", "call_time": T0, "direction": "outbound", "rep_user_id": None},
        {"ghl_message_id": "m2", "ghl_contact_id": "c2", "call_time": T0, "direction": "outbound", "rep_user_id": None},
        {"ghl_message_id": "m3", "ghl_contact_id": "c3", "call_time": T0, "direction": "outbound", "rep_user_id": None},
        {"ghl_message_id": "m4", "ghl_contact_id": "c1", "call_time": T0, "direction": "outbound", "rep_user_id": ROSE},
    ]
    events = [
        {"call_id": "ghlmsg-m1", "status": "busy", "ghl_contact_id": "c1", "start": T0},
        {"call_id": "log-a", "status": "voicemail", "ghl_contact_id": "c2", "start": T0 + timedelta(seconds=1)},
        {"call_id": "log-b", "status": "completed", "ghl_contact_id": "c2", "start": T0 + timedelta(seconds=90)},
        {"call_id": "log-c", "status": "completed", "ghl_contact_id": "c3", "start": T0 + timedelta(minutes=3)},
    ]
    assert ar.match_cora_results(rows, events) == {"m1": "busy", "m2": "voicemail"}   # m3 too far; staff call skipped


@pytest.mark.parametrize("cora,expected", [
    ("voicemail", "voicemail"), ("completed", "connected"), ("no-answer", "no_answer"), ("failed", "failed"),
])
def test_cora_result_used_for_ai_calls_after_ghl_comment_and_judge(cora, expected):
    row = _row(rep_user_id=None, ghl_sub_type="VOICE_AI", duration_seconds=6, call_connected=False, cora_status=cora)
    assert ar.call_outcome(row) == (expected, "cora")
    assert ar.call_outcome(row | {"answered_by_human": False}) == ("voicemail", "judge")
    assert ar.call_outcome(row | {"ghl_call_status": "busy"}) == ("busy", "ghl")


def test_lv_spelling_counts_as_left_voicemail():
    assert ar.comment_outcome("OH invite sent. LV.") == "lvm"


def test_sms_dnd_note_is_not_a_call_failure_reason():
    assert ar.failure_reason("No email. DnD enabled by customer for SMS. Call failed to connect.") == ar.FAILURE_NOT_RECORDED
    assert ar.failure_reason("DND is active for calls") == "Do-not-call"
    assert ar.failure_reason("Lead asked: do not call") == "Do-not-call"


def test_appointments_default_to_admissions_calendars_with_all_available():
    appts = [{"calendar": n, "calendar_id": i} for i, n in [
        ("a", "Admissions - Schedule a Call"), ("b", "Aleem - Call with an Admissions Advisor"),
        ("c", "Taiwo - Schedule a Meeting"), ("d", "Customer Support - Farhat"), ("e", "Business Development"),
        ("f", "Balakrishna")]]
    assert [a["calendar_id"] for a in ar.calendar_scope(appts, None)] == ["a", "b", "c"]
    assert len(ar.calendar_scope(appts, "all")) == 6
    assert [a["calendar_id"] for a in ar.calendar_scope(appts, "d")] == ["d"]


def test_appointment_reads_are_cached_across_requests_minutes_apart():
    from app.services import admissions_report as svc

    class FakeGHL:
        calls = 0

        def list_calendars(self):
            return [{"id": "a", "name": "Admissions - Schedule a Call"}]

        def list_calendar_events(self, cid, s, e):
            FakeGHL.calls += 1
            return []

        def list_appointment_notes(self, i):
            return []

        def list_contact_notes(self, i):
            return []

        def close(self):
            pass

    svc._event_cache.clear()
    with patch.object(svc, "staff_directory", return_value=[]), patch.object(svc, "load_calls", return_value=[]), \
         patch.object(svc, "load_later_calls", return_value=[]):
        for minutes in (0, 3):
            svc.build_report(SimpleNamespace(), SimpleNamespace(), date(2026, 12, 9), date(2026, 12, 15), "week",
                             ar.CallFilters(), now=T0 + timedelta(minutes=minutes), ghl_client=FakeGHL())
    assert FakeGHL.calls == 2   # 2 windows on the first request, none on the second
