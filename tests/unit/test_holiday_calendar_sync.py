"""Extra no-call dates and the daily federal calendar sync (spec/56). No network: the download is injected."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.app_config import get_str, set_config_value
from app.core.campaign_schedule import (
    call_closed_checker,
    is_campaign_active,
    next_active_window_start,
)
from app.core.holidays import (
    federal_calendar_problem,
    holidays_for_year,
    parse_date_list,
    parse_federal_calendar,
)
from app.models import Base, ScheduledJob
from app.models.app_config import AppConfig  # noqa: F401  (registers the table before create_all)
from app.services.holiday_calendar_sync import (
    LAST_OK_KEY,
    SYNCED_KEY,
    sync_federal_calendar,
    unreadable_extra_dates,
)

CT = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _settings(**kw):
    base = dict(
        default_timezone="America/Chicago", holiday_call_pause_enabled=True, holiday_call_pause_extra_dates="",
        holiday_call_pause_synced_dates="", holiday_calendar_sync_enabled=True, holiday_calendar_url="https://x/h.ics",
        new_lead_active_days="0,1,2,3,4,5,6", new_lead_active_start_hour=10, new_lead_active_end_hour=20,
        cold_lead_active_days="0,1,2,3,4", cold_lead_active_start_hour=10, cold_lead_active_end_hour=20,
    )
    return SimpleNamespace(**{**base, **kw})


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


def _federal(year):
    """The 11 observed federal dates of a year, as the official calendar lists them."""
    rules = holidays_for_year(year)
    observed = {d for d in rules if (d.month, d.day) not in ((12, 24), (12, 31)) and d.weekday() < 5}
    return sorted(observed)


def _ics(dates, names=None):
    names = names or {}
    events = "".join(
        "BEGIN:VEVENT\r\nDESCRIPTION:a long note that the calendar wra\r\n ps onto a second line\r\n"
        f"DTSTART;VALUE=DATE:{d:%Y%m%d}\r\nSUMMARY:{names.get(d, 'Holiday')}\r\nEND:VEVENT\r\n"
        for d in dates
    )
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{events}END:VCALENDAR\r\n"


GOOD = _ics(_federal(2026) + _federal(2027))
NEW_HOLIDAY = date(2027, 3, 31)


# ── extra dates ─────────────────────────────────────────────────────────────

def test_parse_date_list_reports_typos():
    dates, invalid = parse_date_list(" 2026-12-26, 2027-02-30 ,Dec 28, 20261229,, 2027-11-26")
    assert dates == {date(2026, 12, 26), date(2027, 11, 26)}
    assert invalid == ["2027-02-30", "Dec 28", "20261229"]


def test_extra_date_closes_calls_and_deferral_skips_it():
    s = _settings(holiday_call_pause_extra_dates="2026-12-26")
    noon = datetime(2026, 12, 26, 12, tzinfo=CT)
    assert not is_campaign_active("New Lead", noon, s, holidays=True)
    assert is_campaign_active("New Lead", noon, s)  # texts and email unaffected
    nxt = next_active_window_start("New Lead", datetime(2026, 12, 23, 21, tzinfo=CT), s, holidays=True)
    assert nxt == datetime(2026, 12, 27, 11, tzinfo=CT)


def test_extra_dates_saved_in_the_database_take_effect(session):
    day = date(2026, 12, 28)
    assert not call_closed_checker(_settings(), session)(day)
    set_config_value(session, "holiday_call_pause_extra_dates", "2026-12-28", updated_by="test")
    assert call_closed_checker(_settings(), session)(day)


def test_added_dates_can_never_reopen_a_rule_holiday():
    s = _settings(holiday_call_pause_extra_dates="junk", holiday_call_pause_synced_dates="2026-01-01")
    assert call_closed_checker(s)(date(2026, 12, 25))


def test_a_long_closure_still_finds_the_next_open_day():
    closed = ",".join((date(2027, 3, 1) + timedelta(days=i)).isoformat() for i in range(30))
    s = _settings(holiday_call_pause_extra_dates=closed)
    nxt = next_active_window_start("New Lead", datetime(2027, 3, 1, 12, tzinfo=CT), s, holidays=True)
    assert nxt == datetime(2027, 3, 31, 11, tzinfo=CT)


def test_switch_off_ignores_all_closed_dates():
    assert call_closed_checker(_settings(holiday_call_pause_enabled=False)) is None


# ── reading the official calendar ───────────────────────────────────────────

def test_parser_reads_wrapped_lines_and_skips_inauguration_day():
    ics = _ics(
        [date(2029, 1, 22), date(2029, 1, 15)],
        {date(2029, 1, 22): "Inauguration Day", date(2029, 1, 15): "Birthday of Martin Luther King\\, Jr."},
    )
    assert parse_federal_calendar(ics) == {date(2029, 1, 15): "Birthday of Martin Luther King, Jr."}


@pytest.mark.parametrize("events", [
    {},
    {d: "x" for d in _federal(2025)},                                    # out of date
    {d: "x" for d in _federal(2026)[:5]},                                # truncated
    {date(2026, 1, 1) + timedelta(days=i): "x" for i in range(60)},      # nonsense
    {d: "x" for d in _federal(2026) + [date(2026, 3, i) for i in (2, 3, 4, 5)]},  # four unknown dates
])
def test_broken_calendars_are_refused(events):
    assert federal_calendar_problem(events, 2026)


def test_a_good_calendar_is_accepted():
    assert federal_calendar_problem(parse_federal_calendar(GOOD), 2026) is None


# ── sync ────────────────────────────────────────────────────────────────────

def test_good_download_is_saved_without_an_alert(session):
    result = sync_federal_calendar(session, _settings(), NOW, fetch=lambda url: GOOD)
    assert (result.status, result.alert, result.new_dates) == ("ok", False, {})
    assert "2027-11-25" in get_str(SYNCED_KEY, session, _settings(), "")
    assert get_str(LAST_OK_KEY, session, _settings(), "")


def test_new_federal_holiday_closes_calls_and_is_reported_once(session):
    ics = _ics(_federal(2026) + _federal(2027) + [NEW_HOLIDAY], {NEW_HOLIDAY: "New Day"})
    first = sync_federal_calendar(session, _settings(), NOW, fetch=lambda url: ics)
    assert first.alert and first.new_dates == {"2027-03-31": "New Day"}
    assert call_closed_checker(_settings(), session)(NEW_HOLIDAY)
    again = sync_federal_calendar(session, _settings(), NOW + timedelta(days=1), fetch=lambda url: ics)
    assert not again.alert and again.new_dates == {}


def test_rejected_download_keeps_the_last_good_copy(session):
    sync_federal_calendar(session, _settings(), NOW, fetch=lambda url: GOOD)
    before = get_str(SYNCED_KEY, session, _settings(), "")
    result = sync_federal_calendar(session, _settings(), NOW, fetch=lambda url: "<html>maintenance</html>")
    assert (result.status, result.alert) == ("rejected", True)
    assert get_str(SYNCED_KEY, session, _settings(), "") == before


def _down(url):
    raise RuntimeError("calendar site down")


def test_one_failed_day_is_quiet_but_a_week_alerts(session):
    sync_federal_calendar(session, _settings(), NOW, fetch=lambda url: GOOD)
    soon = sync_federal_calendar(session, _settings(), NOW + timedelta(days=1), fetch=_down)
    late = sync_federal_calendar(session, _settings(), NOW + timedelta(days=8), fetch=_down)
    assert (soon.status, soon.alert, late.alert) == ("fetch_failed", False, True)
    assert call_closed_checker(_settings(), session)(date(2027, 11, 25))


def test_never_succeeded_alerts_and_rules_still_close_holidays(session):
    result = sync_federal_calendar(session, _settings(), NOW, fetch=_down)
    assert result.alert
    assert call_closed_checker(_settings(), session)(date(2026, 12, 25))


def test_sync_switch_off_does_not_download(session):
    result = sync_federal_calendar(session, _settings(holiday_calendar_sync_enabled=False), NOW, fetch=_down)
    assert result.status == "disabled"


def test_unreadable_extra_dates_are_listed(session):
    set_config_value(session, "holiday_call_pause_extra_dates", "2026-12-26, tomorrow", updated_by="test")
    assert unreadable_extra_dates(session, _settings()) == ["tomorrow"]


# ── worker job ──────────────────────────────────────────────────────────────

def test_job_is_registered_and_routed():
    from app.worker.main import _JOB_QUEUE_ATTRS, get_job_registry

    assert "holiday_calendar_sync" in get_job_registry()
    assert _JOB_QUEUE_ATTRS["holiday_calendar_sync"] == "rq_default_queue"


def test_startup_and_reschedule_never_create_two_daily_chains(session):
    from app.worker.jobs import holiday_calendar_jobs as jobs

    @contextmanager
    def fake_session():
        yield session

    with patch("app.db.get_sync_session", fake_session):
        jobs.start_holiday_calendar_sync()
        jobs.start_holiday_calendar_sync()
    jobs._reschedule(session)
    rows = session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "holiday_calendar_sync")).all()
    assert len(rows) == 1


# ── Settings page save ──────────────────────────────────────────────────────

def test_settings_save_refuses_a_mistyped_date():
    from fastapi import HTTPException

    from app.api.routes.dashboard_v2 import SaveSettingsRequest, save_settings_config

    body = SaveSettingsRequest(operator_id="t", values={"holiday_call_pause_extra_dates": "12/26/2026"})
    with pytest.raises(HTTPException) as err:
        save_settings_config(body, auth=None, session=None)  # refused before any database use
    assert err.value.status_code == 422
