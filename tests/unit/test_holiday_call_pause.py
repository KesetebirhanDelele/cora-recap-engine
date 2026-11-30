"""Holiday call pause (spec/56)."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.core.campaign_schedule import (
    current_window_start,
    is_campaign_active,
    next_active_window_start,
)
from app.core.channel_health import active_day_hours
from app.core.holidays import holidays_for_year, is_call_holiday

CT = ZoneInfo("America/Chicago")


def _settings(**kw):
    base = dict(
        default_timezone="America/Chicago", holiday_call_pause_enabled=True,
        new_lead_active_days="0,1,2,3,4,5,6", new_lead_active_start_hour=10, new_lead_active_end_hour=20,
        cold_lead_active_days="0,1,2,3,4", cold_lead_active_start_hour=10, cold_lead_active_end_hour=20,
    )
    return SimpleNamespace(**{**base, **kw})


def _at(y, m, d, h=12, minute=0):
    return datetime(y, m, d, h, minute, tzinfo=CT)


@pytest.mark.parametrize("day", [date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 31), date(2027, 1, 1)])
def test_the_next_dates_ali_named_are_holidays(day):
    assert is_call_holiday(day)


def test_full_2027_list():
    assert sorted(holidays_for_year(2027)) == [
        date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 5, 31),
        date(2027, 6, 18), date(2027, 6, 19),      # Juneteenth on a Saturday: both
        date(2027, 7, 4), date(2027, 7, 5),        # Sunday: both
        date(2027, 9, 6), date(2027, 10, 11), date(2027, 11, 11), date(2027, 11, 25),
        date(2027, 12, 24), date(2027, 12, 25), date(2027, 12, 31),
    ]


def test_new_year_on_saturday_is_observed_in_the_year_before():
    assert date(2027, 12, 31) in holidays_for_year(2027)
    assert date(2028, 1, 1) in holidays_for_year(2028)


@pytest.mark.parametrize("day", [date(2026, 11, 27), date(2026, 12, 23), date(2026, 12, 28), date(2027, 1, 4)])
def test_ordinary_days_are_not_holidays(day):
    assert not is_call_holiday(day)


@pytest.mark.parametrize("campaign", ["New Lead", "Cold Lead"])
def test_calls_closed_on_a_holiday_but_messages_open(campaign):
    noon = _at(2026, 12, 24)
    assert not is_campaign_active(campaign, noon, _settings(), holidays=True)
    assert is_campaign_active(campaign, noon, _settings())


def test_holiday_is_judged_on_the_local_date_not_utc():
    evening = datetime(2026, 12, 24, 1, 30, tzinfo=ZoneInfo("UTC"))  # 7:30 PM CT on 23 December
    assert is_campaign_active("New Lead", evening, _settings(), holidays=True)


def test_deferred_call_skips_christmas_eve_and_day():
    nxt = next_active_window_start("New Lead", _at(2026, 12, 23, 21), _settings(), holidays=True)
    assert nxt == _at(2026, 12, 26, 11)


def test_deferred_cold_lead_call_skips_holidays_and_weekend():
    nxt = next_active_window_start("Cold Lead", _at(2026, 12, 31, 12), _settings(), holidays=True)
    assert nxt == _at(2027, 1, 4, 11)


def test_before_opening_on_a_holiday_does_not_open_that_day():
    nxt = next_active_window_start("New Lead", _at(2026, 12, 25, 7), _settings(), holidays=True)
    assert nxt == _at(2026, 12, 26, 11)


def test_switch_off_restores_calling():
    off = _settings(holiday_call_pause_enabled=False)
    assert is_campaign_active("New Lead", _at(2026, 12, 25), off, holidays=True)


def test_current_window_start_is_none_on_a_holiday():
    assert current_window_start("New Lead", _at(2026, 12, 25), _settings(), holidays=True) is None


def test_holiday_hours_do_not_count_as_call_silence():
    hours = active_day_hours(_at(2026, 12, 23, 0), _at(2026, 12, 26, 0), {0, 1, 2, 3, 4}, "America/Chicago",
                             closed=is_call_holiday)
    assert hours == 24  # only 23 December counts


def test_dialer_daily_cap_deferral_skips_holidays():
    """Dialer wiring: a call pushed to "tomorrow" on 23 December lands after both Christmas dates."""
    import uuid

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.models import Base, ScheduledJob
    from app.models.app_config import (
        AppConfig,  # noqa: F401  (registers the table before create_all)
    )
    from app.worker.jobs.outbound_jobs import daily_cap_deferral

    now = _at(2037, 12, 23, 13)  # far future: the slot search never returns a time already past
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        def job(status):
            row = ScheduledJob(
                id=str(uuid.uuid4()), job_type="launch_outbound_call", entity_type="lead", entity_id="x", run_at=now,
                status=status, payload_json={"contact_id": "x"}, version=0, created_at=now, updated_at=now,
            )
            session.add(row)
            session.flush()
            return row

        job("completed")
        job("completed")
        run_at = daily_cap_deferral(
            session, _settings(), job=job("pending"), payload={"contact_id": "x"}, contact_id="x", phone="",
            campaign_name="New Lead", contact_tz="America/Chicago", now=now,
        )
    assert run_at.astimezone(CT) == _at(2037, 12, 26, 11)
