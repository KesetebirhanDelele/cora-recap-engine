"""Kes 2026-12-05: a call GHL will not place today goes to the next allowed window (Friday evening -> Monday 10 AM),
and a handoff GHL can never dial (Canadian or invalid number) is not waited for. Made-up 555 numbers only (public repo)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core import shared_agent_schedule as sas
from app.core.phone_region import parse_allowed
from app.models.scheduled_job import ScheduledJob
from app.services import shared_agent_preflight as pre
from app.services import shared_voice_ingest as ing
from app.services.shared_voice_handoff import HandoffRequest
from tests.unit.test_shared_agent_preflight import (  # noqa: F401 - fixture
    WEEKDAYS,
    FakeGhl,
    ct,
    session,
)
from tests.unit.test_shared_voice_result import T0, FakeConversations, jobs, row, seed
from tests.unit.test_shared_voice_result import FakeGhl as FakeLogs

EASTERN, CENTRAL, PACIFIC = "+12125550143", "+12145550143", "+12135550143"     # New York, Dallas, Los Angeles
CANADA, INVALID = "+16045550143", "+11235550100"
FRI = (2026, 12, 4)
MON_10 = ct(2026, 12, 7, 10, 0)
SAT_10 = ct(2026, 12, 5, 10, 0)
ALL_DAYS = sas.Schedule()
MON_FRI = frozenset({0, 1, 2, 3, 4})


# ── the rule: one cutoff for every call ──
@pytest.mark.parametrize("h,m,late", [(10, 0, False), (18, 44, False), (18, 45, True), (19, 0, True), (19, 59, True)])
def test_no_handoff_at_or_after_6_45_pm_central(h, m, late):
    assert sas.too_late_for_today(ALL_DAYS, ct(*FRI, h, m)) is late


def test_the_cutoff_is_in_central_time_in_summer_too():
    assert sas.too_late_for_today(ALL_DAYS, ct(2026, 7, 10, 18, 44)) is False
    assert sas.too_late_for_today(ALL_DAYS, ct(2026, 7, 10, 18, 45)) is True


def test_the_next_window_after_a_friday_is_monday_10_am_when_weekends_are_off():
    assert sas.next_day_open(WEEKDAYS, ct(*FRI, 19, 0)) == MON_10
    assert sas.next_day_open(ALL_DAYS, ct(*FRI, 19, 0)) == SAT_10


# ── the pre-call check ──
def _req(phone):
    return HandoffRequest(job_id="job-late", purpose="p", organization="o", script="s", facts="f", contact_id=phone,
                          phone=phone, campaign_name="Cold Lead")


def test_a_friday_7_pm_eastern_call_goes_to_monday_10_am_not_saturday(session):  # noqa: F811
    ghl = FakeGhl()
    out = pre.check_preflight(session, ghl, _req(EASTERN), ALL_DAYS, now=ct(*FRI, 19, 0), campaign_days=MON_FRI)
    assert (out.action, out.defer_until, out.reason) == ("defer", MON_10, "too_late_for_ghl_today")
    assert ghl.reads == 0                                     # decided without reading GHL


def test_without_the_campaign_days_the_ghl_days_decide(session):  # noqa: F811
    out = pre.check_preflight(session, FakeGhl(), _req(EASTERN), ALL_DAYS, now=ct(*FRI, 19, 0))
    assert out.defer_until == SAT_10


def test_after_the_window_closes_on_friday_the_hold_also_skips_the_weekend(session):  # noqa: F811
    out = pre.check_preflight(session, FakeGhl(), _req(CENTRAL), ALL_DAYS, now=ct(*FRI, 20, 30), campaign_days=MON_FRI)
    assert (out.defer_until, out.reason) == (MON_10, "outside_ghl_window")


@pytest.mark.parametrize("phone", [EASTERN, CENTRAL, PACIFIC])
def test_every_number_is_held_after_the_cutoff_whatever_its_time_zone(session, phone):  # noqa: F811
    out = pre.check_preflight(session, FakeGhl(), _req(phone), ALL_DAYS, now=ct(*FRI, 18, 50), campaign_days=MON_FRI)
    assert (out.defer_until, out.reason) == (MON_10, "too_late_for_ghl_today")


def test_a_call_at_6_44_pm_still_goes_out_today(session):  # noqa: F811
    out = pre.check_preflight(session, FakeGhl(), _req(EASTERN), ALL_DAYS, now=ct(*FRI, 18, 44), campaign_days=MON_FRI)
    assert out.action == "go"


def test_a_thursday_evening_eastern_call_goes_to_friday(session):  # noqa: F811
    out = pre.check_preflight(session, FakeGhl(), _req(EASTERN), ALL_DAYS, now=ct(2026, 12, 3, 19, 30), campaign_days=MON_FRI)
    assert out.defer_until == ct(*FRI, 10, 0)


# ── the result reader: a number GHL can never dial is not waited for ──
def _seed_number(sess, phone):
    seed(sess)
    job = sess.scalars(select(ScheduledJob).where(ScheduledJob.id == "job-1")).one()
    job.payload_json = {**job.payload_json, "phone_number": phone, "contact_id": phone}
    sess.commit()


@pytest.mark.parametrize("phone,code", [(CANADA, "phone_outside_callable_countries:CA"), (INVALID, "phone_invalid")])
def test_a_handoff_ghl_cannot_dial_is_closed_without_waiting_or_alerting(session, phone, code):  # noqa: F811
    _seed_number(session, phone)
    out = ing.ingest_handoff_result(session, FakeLogs([]), "job-1", now=T0 + timedelta(minutes=20),
                                    conversations_client=FakeConversations([]))
    assert out.status == "not_dialable" and out.reasons == [code]
    r = row(session)
    assert r.error == f"not_dialable:{code}" and r.result_at is not None and r.ghl_call_id is None
    assert jobs(session, "process_call_event") == []


def test_a_canadian_handoff_is_still_waited_for_once_canada_is_allowed(session):  # noqa: F811
    _seed_number(session, CANADA)
    out = ing.ingest_handoff_result(session, FakeLogs([]), "job-1", now=T0 + timedelta(minutes=20),
                                    callable_regions=parse_allowed("US,CA"))
    assert out.status == "waiting"


def test_a_us_handoff_with_no_call_yet_still_waits(session):  # noqa: F811
    _seed_number(session, EASTERN)
    assert ing.ingest_handoff_result(session, FakeLogs([]), "job-1", now=T0 + timedelta(minutes=20)).status == "waiting"


def test_the_reader_job_does_not_reschedule_or_alert_for_a_not_dialable_handoff(session):  # noqa: F811
    from tests.unit.test_shared_voice_result import run_job

    m = run_job(session, ing.IngestOutcome("not_dialable", reasons=["phone_invalid"]))
    assert jobs(session, ing.INGEST_JOB_TYPE) == []
    m.exception.assert_not_called()
    m.complete.assert_called_once()
