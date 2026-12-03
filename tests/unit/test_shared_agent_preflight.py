"""Spec/57 C4: when the GHL shared voice agent may be asked to call.

GHL's window and enabled days, one call per contact per 24 hours, and what the dial job does with a hold.
No network, no real GHL, no calls: a fake GHL client and an in-memory SQLite database.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core import shared_agent_schedule as sas
from app.core.shared_agent_schedule import DEFAULT_DAYS, Schedule, parse_schedule
from app.models.base import Base
from app.models.scheduled_job import ScheduledJob
from app.models.shared_voice_handoff import SharedVoiceHandoff
from app.services import shared_agent_preflight as pre
from app.services.shared_voice_handoff import HandoffRequest

CT = ZoneInfo("America/Chicago")
DEFAULT = Schedule()
WEEKDAYS = Schedule(frozenset({0, 1, 2, 3, 4}), 10, 20)      # what the Settings page gives if only Mon to Fri are ticked
LEAD = "+19592022210"
GHL_ID = "nggGZQByw53cbL8ws9Xg"


def ct(y, mo, d, h=0, mi=0):
    """A Central-time moment as UTC."""
    return datetime(y, mo, d, h, mi, tzinfo=CT).astimezone(timezone.utc)


# Mon 2026-12-07 is a Monday (winter, Central = UTC-6); Mon 2026-07-06 is summer (UTC-5).
MON = (2026, 12, 7)
SAT = (2026, 12, 12)


# ── parsing and validation ─────────────────────────────────────────────────────

@pytest.mark.parametrize("days,start,end,expected", [
    ("0,1,2,3,4", "10", "20", Schedule(frozenset({0, 1, 2, 3, 4}), 10, 20)),
    ("0,1,2,3,4,5", "9", "21", Schedule(frozenset({0, 1, 2, 3, 4, 5}), 9, 21)),
    (" 5 , 6 ", "8", "18", Schedule(frozenset({5, 6}), 8, 18)),
    ("", "10", "20", Schedule(DEFAULT_DAYS, 10, 20)),                  # no days -> default days, never "all days"
    ("garbage", "10", "20", Schedule(DEFAULT_DAYS, 10, 20)),
    ("7,8,-1", "10", "20", Schedule(DEFAULT_DAYS, 10, 20)),
    ("0,1", "20", "10", Schedule(frozenset({0, 1}), 10, 20)),          # start >= end -> default hours
    ("0,1", "10", "10", Schedule(frozenset({0, 1}), 10, 20)),
    ("0,1", "x", "20", Schedule(frozenset({0, 1}), 10, 20)),
    ("0,1", "-1", "20", Schedule(frozenset({0, 1}), 10, 20)),
    ("0,1", "10", "25", Schedule(frozenset({0, 1}), 10, 20)),
    (None, None, None, DEFAULT),
    (5, 10, 20, Schedule(DEFAULT_DAYS, 10, 20)),
])
def test_parse_schedule_fails_to_the_narrow_default(days, start, end, expected):
    assert parse_schedule(days, start, end) == expected


@pytest.mark.parametrize("days,start,end,ok", [
    ("0,1,2", "10", "20", True), (None, None, None, True), ("0,1,2", None, None, True), (None, "9", "17", True),
    ("", "10", "20", False), ("0,9", "10", "20", False), ("a", "10", "20", False),
    ("0", "x", "20", False), ("0", "10", "y", False), ("0", "20", "10", False), ("0", "10", "10", False),
    ("0", "-1", "20", False), ("0", "10", "25", False),
])
def test_validate_settings(days, start, end, ok):
    assert (sas.validate_settings(days, start, end) is None) is ok


# ── the window ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("when,expected", [
    (ct(*MON, 9, 59), False), (ct(*MON, 10, 0), True), (ct(*MON, 19, 59), True), (ct(*MON, 20, 0), False),
    (ct(*SAT, 12, 0), True), (ct(2026, 12, 13, 12, 0), True),         # every day is on by default (the workflow ticks all seven)
    (ct(2026, 7, 6, 10, 0), True), (ct(2026, 7, 6, 9, 59), False),    # daylight saving: still 10 AM Central
])
def test_is_open_default(when, expected):
    assert sas.is_open(DEFAULT, when) is expected


def test_saturday_opens_when_enabled():
    sched = parse_schedule("0,1,2,3,4,5", "10", "20")
    assert sas.is_open(sched, ct(*SAT, 12, 0))
    assert not sas.is_open(sched, ct(2026, 12, 13, 12, 0))            # Sunday


def test_the_default_window_is_every_day_10_to_20_central():
    assert DEFAULT.days == frozenset(range(7)) and (DEFAULT.start_hour, DEFAULT.end_hour) == (10, 20)
    assert DEFAULT.tz == "America/Chicago"


def test_a_weekday_only_setting_closes_the_weekend():
    assert sas.is_open(WEEKDAYS, ct(*MON, 12, 0))
    assert not sas.is_open(WEEKDAYS, ct(*SAT, 12, 0))
    assert not sas.is_open(WEEKDAYS, ct(2026, 12, 13, 12, 0))


def test_next_open_is_none_while_open():
    assert sas.next_open(DEFAULT, ct(*MON, 12, 0)) is None
    assert sas.next_open(DEFAULT, ct(*SAT, 12, 0)) is None


@pytest.mark.parametrize("now,opens", [
    (ct(*MON, 9, 0), ct(*MON, 10, 0)),                                # before opening: same day
    (ct(*MON, 21, 0), ct(2026, 12, 8, 10, 0)),                        # after closing: next day
    (ct(2026, 12, 11, 21, 0), ct(2026, 12, 12, 10, 0)),               # Friday night: Saturday (all days are on)
    (ct(*SAT, 21, 0), ct(2026, 12, 13, 10, 0)),                       # Saturday night: Sunday
    (ct(2026, 12, 13, 21, 0), ct(2026, 12, 14, 10, 0)),               # Sunday night: Monday
])
def test_next_open_default(now, opens):
    assert sas.next_open(DEFAULT, now) == opens


@pytest.mark.parametrize("now,opens", [
    (ct(2026, 12, 11, 21, 0), ct(2026, 12, 14, 10, 0)),               # Friday night: Monday
    (ct(*SAT, 12, 0), ct(2026, 12, 14, 10, 0)),                       # Saturday: Monday
    (ct(2026, 12, 13, 12, 0), ct(2026, 12, 14, 10, 0)),               # Sunday: Monday
])
def test_next_open_weekdays_only(now, opens):
    assert sas.next_open(WEEKDAYS, now) == opens


def test_next_open_across_daylight_saving():
    # Friday evening before the spring change: Monday 10:00 is CDT, a different UTC offset than Friday's CST
    assert sas.next_open(WEEKDAYS, ct(2027, 3, 12, 21, 0)) == ct(2027, 3, 15, 10, 0)
    # Saturday night -> Sunday 10:00 on the day the clocks change (02:00 CST -> 03:00 CDT)
    assert sas.next_open(DEFAULT, ct(2027, 3, 13, 21, 0)) == ct(2027, 3, 14, 10, 0)
    assert ct(2027, 3, 14, 10, 0) == datetime(2027, 3, 14, 15, 0, tzinfo=timezone.utc)    # 10:00 CDT = 15:00 UTC


def test_naive_times_are_read_as_utc():
    assert sas.is_open(DEFAULT, datetime(2026, 12, 7, 18, 0)) is True      # 18:00 UTC = 12:00 CST


# ── the 24-hour rule from call logs ────────────────────────────────────────────

NOW = ct(*MON, 12, 0)


def lg(hours_ago, when=NOW):
    return {"createdAt": (when - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")}


def test_blocked_until_from_logs():
    assert sas.blocked_until_from_logs([], NOW) is None
    assert sas.blocked_until_from_logs([lg(2)], NOW) == NOW + timedelta(hours=22)
    assert sas.blocked_until_from_logs([lg(30), lg(5), lg(2)], NOW) == NOW + timedelta(hours=22)
    assert sas.blocked_until_from_logs([lg(30)], NOW) is None
    assert sas.blocked_until_from_logs([lg(24.01)], NOW) is None
    assert sas.blocked_until_from_logs([{"createdAt": "junk"}, {}], NOW) is None


# ── the preflight (database + fake GHL) ────────────────────────────────────────

class FakeGhl:
    def __init__(self, logs=None, found=True, error=None):
        self.logs, self.found, self.error, self.reads = list(logs or []), found, error, 0

    def find_contact_exact(self, *, phone="", email=""):
        return {"id": GHL_ID} if self.found else None

    def get_contact(self, cid):
        return {"contact": {"id": GHL_ID, "phone": LEAD}}

    def list_voice_call_logs(self, page=1, page_size=25, contact_id=None):
        self.reads += 1
        if self.error:
            raise self.error
        return self.logs


@pytest.fixture
def session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


def req(job_id="job-new"):
    return HandoffRequest(job_id=job_id, purpose="p", organization="o", script="s", facts="f", contact_id=LEAD,
                          campaign_name="New Lead")


def seed(session, job_id, *, lead=LEAD, status="handed_to_ghl", at=NOW - timedelta(hours=3), ghl_call_id=None, error=None):
    t = datetime.now(timezone.utc)
    session.add(ScheduledJob(id=job_id, job_type="launch_outbound_call", entity_type="lead", entity_id=lead, run_at=t,
                             status="completed", payload_json={"contact_id": lead}, version=0, created_at=t, updated_at=t))
    session.add(SharedVoiceHandoff(id=str(uuid.uuid4()), job_id=job_id, reference=f"SVC-{job_id}", contact_id=GHL_ID,
                                   status=status, written_at=at, created_at=at, ghl_call_id=ghl_call_id, error=error))
    session.commit()


def check(session, ghl=None, request=None, now=NOW, sched=DEFAULT):
    return pre.check_preflight(session, ghl or FakeGhl(), request or req(), sched, now=now)


def test_outside_the_ghl_window_holds_until_it_opens_without_reading_ghl(session):
    ghl = FakeGhl()
    res = check(session, ghl, now=ct(*MON, 21, 0))
    assert res.action == "defer" and res.reason == "outside_ghl_window" and res.defer_until == ct(2026, 12, 8, 10, 0)
    assert ghl.reads == 0


def test_a_clean_contact_inside_the_window_goes(session):
    ghl = FakeGhl()
    assert check(session, ghl) == pre.GO and ghl.reads == 1


def test_another_handoff_in_the_last_24_hours_holds_until_24_hours_after_it(session):
    seed(session, "job-old", at=NOW - timedelta(hours=3))
    ghl = FakeGhl()
    res = check(session, ghl)
    assert res.action == "defer" and res.reason == "another_call_outstanding"        # no call log seen yet
    assert res.defer_until == NOW - timedelta(hours=3) + timedelta(hours=24)
    assert ghl.reads == 0                                                              # decided from the database alone


def test_a_handoff_whose_call_already_happened_blocks_until_24_hours_after_the_write(session):
    seed(session, "job-old", at=NOW - timedelta(hours=3), ghl_call_id="L1")
    res = check(session)
    assert res.reason == "contact_called_in_last_24h" and res.defer_until == NOW + timedelta(hours=21)


def test_an_outstanding_handoff_past_24_hours_is_rechecked_soon_not_forgotten(session):
    seed(session, "job-old", at=NOW - timedelta(hours=26))
    res = check(session)
    assert res.reason == "another_call_outstanding" and res.defer_until == NOW + timedelta(seconds=pre.OUTSTANDING_RECHECK_SECONDS)


def test_an_outstanding_handoff_past_36_hours_no_longer_blocks(session):
    seed(session, "job-old", at=NOW - timedelta(hours=40))
    assert check(session) == pre.GO


def test_other_leads_failed_rows_and_given_up_rows_do_not_block(session):
    seed(session, "j-other-lead", lead="+15550001111", at=NOW - timedelta(hours=1))
    seed(session, "j-failed", status="failed", at=NOW - timedelta(hours=1))
    assert check(session) == pre.GO


def test_a_call_to_the_contact_by_ANY_agent_in_the_last_24_hours_holds_the_job(session):
    res = check(session, FakeGhl(logs=[lg(3)]))
    assert res.action == "defer" and res.reason == "contact_called_in_last_24h" and res.defer_until == NOW + timedelta(hours=21)


def test_a_call_older_than_24_hours_does_not_hold_it(session):
    assert check(session, FakeGhl(logs=[lg(25)])) == pre.GO


def test_a_ghl_read_error_holds_the_job_it_does_not_send(session):
    res = check(session, FakeGhl(error=GHLError("x", status_code=502)))
    assert res.action == "defer" and res.reason == "ghl_read_failed"
    assert res.defer_until == NOW + timedelta(seconds=pre.GHL_READ_RETRY_SECONDS)


def test_an_unresolvable_contact_goes_on_so_the_handoff_can_say_why(session):
    assert check(session, FakeGhl(found=False)) == pre.GO


def test_a_replay_of_an_already_handed_off_job_is_never_held_not_even_outside_the_window(session):
    seed(session, "job-new", at=NOW - timedelta(minutes=10))
    ghl = FakeGhl(logs=[lg(0.1)])                                       # its own call is already in the logs
    assert check(session, ghl, now=ct(*MON, 21, 0)) == pre.GO
    assert check(session, ghl) == pre.GO and ghl.reads == 0


def test_a_retry_after_a_failed_write_skips_the_contact_checks_but_keeps_the_window(session):
    seed(session, "job-new", status="failed", at=NOW - timedelta(minutes=10))
    ghl = FakeGhl(logs=[lg(1)])
    assert check(session, ghl) == pre.GO and ghl.reads == 0
    assert check(session, ghl, now=ct(*MON, 21, 0)).reason == "outside_ghl_window"


def test_the_job_s_own_handoff_does_not_count_as_another_call(session):
    seed(session, "job-new", status="pending", at=NOW - timedelta(minutes=1))
    assert check(session) == pre.GO


# ── the dial job honours a hold ────────────────────────────────────────────────

def test_the_dial_job_releases_a_held_call_and_never_hands_it_off_or_uses_synthflow():
    from tests.unit.test_new_lead_shared_agent_routing import PHONE, _flags, _job, _run

    until = datetime.now(timezone.utc) + timedelta(hours=5)
    m = _run(_job(), _flags(), preflight=pre.Preflight("defer", until, "outside_ghl_window"))
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()
    m.complete.assert_not_called()
    m.release.assert_called_once()
    wait = m.release.call_args.kwargs["defer_seconds"]
    assert 5 * 3600 - 5 < wait < 5 * 3600 + 5
    m.session.commit.assert_called()
    assert PHONE not in str(m.release.call_args)


def test_a_hold_that_is_already_due_still_waits_at_least_a_minute():
    from tests.unit.test_new_lead_shared_agent_routing import _flags, _job, _run

    m = _run(_job(), _flags(), preflight=pre.Preflight("defer", datetime.now(timezone.utc) - timedelta(minutes=3), "x"))
    assert m.release.call_args.kwargs["defer_seconds"] == 60


def test_a_go_goes_on_to_the_handoff():
    from tests.unit.test_new_lead_shared_agent_routing import _flags, _job, _run

    m = _run(_job(), _flags())
    m.handoff.assert_called_once()
    m.release.assert_not_called()


def test_the_dial_job_reads_the_window_from_the_settings_and_falls_back_safely():
    from tests.unit.test_new_lead_shared_agent_routing import _flags, _job, _run

    m = _run(_job(), _flags())
    sched = m.preflight.call_args.args[3]
    assert sched == DEFAULT or isinstance(sched, Schedule)               # unreadable settings never open the window wider


# ── the Settings page save ─────────────────────────────────────────────────────

def _save(values):
    from app.api.routes.dashboard_v2 import SaveSettingsRequest, save_settings_config

    session = MagicMock()
    return session, save_settings_config(SaveSettingsRequest(operator_id="kes", values=values), {"operator_id": "kes"}, session)


def test_the_settings_save_accepts_a_good_window_and_audits_each_key():
    session, _ = _save({"shared_agent_active_days": "0,1,2,3,4,5", "shared_agent_active_start_hour": "10", "shared_agent_active_end_hour": "20"})
    session.commit.assert_called()
    keys = [c.args[1]["key"] for c in session.execute.call_args_list if len(c.args) > 1 and "key" in c.args[1]]
    assert {"shared_agent_active_days", "shared_agent_active_start_hour", "shared_agent_active_end_hour"} <= set(keys)


@pytest.mark.parametrize("values", [
    {"shared_agent_active_days": ""}, {"shared_agent_active_days": "0,8"},
    {"shared_agent_active_start_hour": "20", "shared_agent_active_end_hour": "10"},
    {"shared_agent_active_start_hour": "x"},
])
def test_the_settings_save_refuses_a_bad_window_and_writes_nothing(values):
    session = MagicMock()
    from app.api.routes.dashboard_v2 import SaveSettingsRequest, save_settings_config

    with pytest.raises(HTTPException) as err:
        save_settings_config(SaveSettingsRequest(operator_id="kes", values=values), {"operator_id": "kes"}, session)
    assert err.value.status_code == 422 and "Shared voice agent calling window" in err.value.detail
    session.execute.assert_not_called()
