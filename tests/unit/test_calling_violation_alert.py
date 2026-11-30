"""One alert per calling-rule problem (spec/56). No network: the email sender is replaced."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.app_config import set_config_value
from app.models import Base, ScheduledJob
from app.models.alert_event import AlertEvent
from app.models.app_config import AppConfig  # noqa: F401  (registers the table before create_all)
from app.models.call_event import CallEvent
from app.services.calling_violation_alert import (
    HOLIDAY_ALERT,
    WINDOW_ALERT,
    judge,
    run_calling_violation_check,
)

CT = ZoneInfo("America/Chicago")
ALL_DAYS = set(range(7))


def _at(d, h, m=0):
    return datetime(2026, 12, d, h, m, tzinfo=CT).astimezone(timezone.utc)


START = _at(1, 12)  # the first check, which sets the "rules since" marker


def _settings(**kw):
    base = dict(
        default_timezone="America/Chicago", holiday_call_pause_enabled=True, holiday_call_pause_extra_dates="",
        holiday_call_pause_synced_dates="", calling_violation_alert_enabled=True,
        new_lead_active_days="0,1,2,3,4,5,6", new_lead_active_start_hour=10, new_lead_active_end_hour=20,
        cold_lead_active_days="0,1,2,3,4", cold_lead_active_start_hour=10, cold_lead_active_end_hour=20,
        shadow_mode_enabled=False,
    )
    return SimpleNamespace(**{**base, **kw})


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


@pytest.fixture
def mail():
    flags = SimpleNamespace(shadow_mode_enabled=False)
    with patch("app.services.alerting._send_alert_email") as send, \
         patch("app.core.mode_flags.get_mode_flags", return_value=flags):
        yield send


def _call(session, at, phone="+15550001111", campaign="New Lead", direction="outbound"):
    uid = str(uuid.uuid4())
    session.add(CallEvent(
        id=uid, call_id=uid, dedupe_key=uid, direction=direction, status="completed", campaign_name=campaign,
        call_started_at=at, created_at=at, raw_payload_json={"phone_number_to": phone, "timezone": "US/Central"},
    ))
    session.flush()


def _launch(session, at, phone="+15550001111", campaign="New Lead"):
    session.add(ScheduledJob(
        id=str(uuid.uuid4()), job_type="launch_outbound_call", entity_type="lead", entity_id="x", run_at=at,
        status="completed", payload_json={"phone_number": phone, "campaign_name": campaign}, version=0,
        created_at=at, updated_at=at,
    ))
    session.flush()


def _check(session, now, settings=None):
    return run_calling_violation_check(session, settings or _settings(), now)


def _alerts(session, kind=None):
    rows = session.scalars(select(AlertEvent)).all()
    return [r for r in rows if kind is None or r.alert_type == kind]


def _resolve(session, alert, at):
    alert.status, alert.resolved_at = "resolved", at
    session.flush()


# ── the rule ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("hour,minute,expected", [
    (9, 59, WINDOW_ALERT), (10, 0, None), (19, 59, None), (20, 4, None), (20, 5, WINDOW_ALERT), (21, 50, WINDOW_ALERT),
])
def test_window_edges_with_closing_grace(hour, minute, expected):
    assert judge(datetime(2026, 12, 2, hour, minute, tzinfo=CT), ALL_DAYS, 10, 20, None) == expected


def test_widening_the_settings_does_not_hide_a_call_after_9pm():
    assert judge(datetime(2026, 12, 2, 21, 30, tzinfo=CT), ALL_DAYS, 6, 23, None) == WINDOW_ALERT
    assert judge(datetime(2026, 12, 2, 7, 0, tzinfo=CT), ALL_DAYS, 6, 23, None) == WINDOW_ALERT


def test_a_closed_day_of_week_is_a_window_violation():
    assert judge(datetime(2026, 12, 5, 12, 0, tzinfo=CT), {0, 1, 2, 3, 4}, 10, 20, None) == WINDOW_ALERT


# ── one alert per problem ───────────────────────────────────────────────────

def test_ten_bad_calls_make_one_alert_and_one_email(session, mail):
    _check(session, START)
    for i in range(10):
        _call(session, _at(1, 21, i), phone=f"+1555000{i:04d}")
        _check(session, _at(1, 21, i) + timedelta(minutes=1))
    assert len(_alerts(session)) == 1
    assert _alerts(session)[0].current_value == 10
    assert mail.call_count == 1


def test_ten_calls_found_in_one_pass_make_one_alert(session, mail):
    _check(session, START)
    for i in range(10):
        _call(session, _at(1, 21, i), phone=f"+1555000{i:04d}")
    assert _check(session, _at(1, 22)) == {WINDOW_ALERT: 10}
    assert (len(_alerts(session)), mail.call_count) == (1, 1)


def test_repeat_on_later_nights_stays_silent_while_open_or_acknowledged(session, mail):
    _check(session, START)
    _call(session, _at(1, 21))
    _check(session, _at(1, 21, 20))
    _alerts(session)[0].status = "acknowledged"
    _call(session, _at(5, 21), phone="+15550002222")
    _check(session, _at(5, 21, 20))
    assert (len(_alerts(session)), mail.call_count) == (1, 1)
    assert _alerts(session)[0].current_value == 2


def test_after_resolve_old_calls_stay_quiet_and_a_new_one_alerts(session, mail):
    _check(session, START)
    _call(session, _at(1, 21))
    _check(session, _at(1, 21, 20))
    _resolve(session, _alerts(session)[0], _at(1, 22))
    assert _check(session, _at(1, 22, 5)) == {}
    assert mail.call_count == 1
    _call(session, _at(2, 21), phone="+15550003333")
    _check(session, _at(2, 21, 20))
    assert (len(_alerts(session)), mail.call_count) == (2, 2)


def test_holiday_calls_are_their_own_single_alert(session, mail):
    _check(session, START)
    _call(session, _at(1, 21))
    for i in range(5):
        _call(session, _at(24, 12, i), phone=f"+1555111{i:04d}")
    # The first problem is still open when the holiday one starts.
    _check(session, _at(1, 21, 20))
    _check(session, _at(24, 13))
    assert len(_alerts(session, HOLIDAY_ALERT)) == 1
    assert _alerts(session, HOLIDAY_ALERT)[0].current_value == 5
    assert (len(_alerts(session, WINDOW_ALERT)), mail.call_count) == (1, 2)


def test_extra_no_call_date_is_enforced(session, mail):
    set_config_value(session, "holiday_call_pause_extra_dates", "2026-12-02", updated_by="test")
    _check(session, START)
    _call(session, _at(2, 12))
    assert _check(session, _at(2, 13)) == {HOLIDAY_ALERT: 1}


# ── no false alarms ─────────────────────────────────────────────────────────

def test_allowed_inbound_and_other_campaign_calls_are_quiet(session, mail):
    _check(session, START)
    _call(session, _at(2, 12))
    _call(session, _at(2, 23), direction="inbound")
    _call(session, _at(2, 23), campaign="Inbound")
    assert _check(session, _at(2, 23, 30)) == {}
    assert mail.call_count == 0


def test_calls_made_before_the_current_rules_are_not_judged(session, mail):
    _call(session, _at(1, 8, 30))
    assert _check(session, START) == {}
    narrowed = _settings(new_lead_active_start_hour=13)
    _call(session, _at(1, 12, 30), phone="+15550004444")
    assert _check(session, _at(1, 14), narrowed) == {}


def test_a_launch_and_its_call_record_count_once(session, mail):
    _check(session, START)
    _launch(session, _at(1, 21, 0))
    _call(session, _at(1, 21, 1))
    assert _check(session, _at(1, 21, 30)) == {WINDOW_ALERT: 1}


def test_a_launch_with_no_call_record_is_still_caught(session, mail):
    _check(session, START)
    _launch(session, _at(1, 21, 0))
    assert _check(session, _at(1, 21, 30)) == {WINDOW_ALERT: 1}


def test_shadow_mode_launches_are_not_calls(session, mail):
    _check(session, START)
    _launch(session, _at(1, 21, 0))
    with patch("app.core.mode_flags.get_mode_flags", return_value=SimpleNamespace(shadow_mode_enabled=True)):
        assert _check(session, _at(1, 21, 30)) == {}


def test_switch_off(session, mail):
    _call(session, _at(1, 21))
    assert _check(session, _at(1, 21, 30), _settings(calling_violation_alert_enabled=False)) == {}


def test_email_shows_only_the_last_four_digits(session, mail):
    _check(session, START)
    _call(session, _at(1, 21), phone="+15558675309")
    _check(session, _at(1, 21, 20))
    message = mail.call_args.kwargs["message"]
    assert "5309" in message and "5558675309" not in message


def test_alert_check_is_wired_into_the_metrics_cycle():
    import inspect

    from app.services.alerting import evaluate_alerts

    assert "run_calling_violation_check" in inspect.getsource(evaluate_alerts)
