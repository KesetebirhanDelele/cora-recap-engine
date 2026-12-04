"""Spec/57 C1 and C3: the New Lead dialer switch (synthflow | shared_voice_agent | off).

No network, no database, no calls. Covers: the pure helpers, the mode-flag reader, the dashboard validation and its audit
write, and the dial-time hold in launch_outbound_call_job.
"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.core.new_lead_dialer import (
    DEFAULT_DIALER,
    OFF,
    SELECTABLE_DIALERS,
    SHARED_VOICE_AGENT,
    SYNTHFLOW,
    is_new_lead_campaign,
    normalize_dialer,
)

# ── Pure helpers ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("synthflow", SYNTHFLOW),
    ("off", OFF),
    ("  OFF  ", OFF),
    ("Synthflow", SYNTHFLOW),
    ("shared_voice_agent", SHARED_VOICE_AGENT),
    (" Shared_Voice_Agent ", SHARED_VOICE_AGENT),
    # Fails SAFE: unknown, empty and wrong types all mean today's behaviour.
    ("ghl", SYNTHFLOW),
    ("", SYNTHFLOW),
    (None, SYNTHFLOW),
    (True, SYNTHFLOW),
    (0, SYNTHFLOW),
])
def test_normalize_dialer_table(raw, expected):
    assert normalize_dialer(raw) == expected


def test_default_is_synthflow_and_all_three_are_selectable():
    assert DEFAULT_DIALER == SYNTHFLOW
    assert SELECTABLE_DIALERS == frozenset({SYNTHFLOW, SHARED_VOICE_AGENT, OFF})


@pytest.mark.parametrize("name,expected", [
    ("New Lead", True), ("New_Lead", True), ("new lead", True), ("  NEW_LEAD ", True),
    ("Cold Lead", False), ("Cold_Lead", False), ("Inbound", False), ("", False), (None, False),
])
def test_is_new_lead_campaign(name, expected):
    assert is_new_lead_campaign(name) is expected


# ── Mode-flag reader ───────────────────────────────────────────────────────────

def _read_flags(stored: str | None):
    """get_mode_flags with app_config returning `stored` for new_lead_dialer and defaults for everything else."""
    from app.core.mode_flags import get_mode_flags

    def fake_get_str(key, session, settings, fallback=""):
        if key == "new_lead_dialer":
            return stored if stored is not None else fallback
        return fallback

    def fake_get_bool(key, session, settings, fallback=False):
        return fallback

    with patch("app.core.app_config.get_str", side_effect=fake_get_str), \
         patch("app.core.app_config.get_bool", side_effect=fake_get_bool):
        return get_mode_flags(MagicMock(), SimpleNamespace())


def test_reader_default_when_nothing_stored():
    assert _read_flags(None).new_lead_dialer == SYNTHFLOW


def test_reader_returns_off_when_stored():
    flags = _read_flags("off")
    assert flags.new_lead_dialer == OFF
    assert flags.as_dict()["new_lead_dialer"] == OFF


def test_reader_returns_the_shared_agent_when_stored():
    assert _read_flags("shared_voice_agent").new_lead_dialer == SHARED_VOICE_AGENT


@pytest.mark.parametrize("stored", ["garbage", ""])
def test_reader_unknown_value_reads_as_synthflow(stored):
    assert _read_flags(stored).new_lead_dialer == SYNTHFLOW


def test_db_failure_gives_safe_defaults_with_synthflow():
    from app.core.mode_flags import get_mode_flags

    with patch("app.core.app_config.get_bool", side_effect=RuntimeError("db down")):
        flags = get_mode_flags(MagicMock(), SimpleNamespace())
    assert flags.shadow_mode_enabled is True          # the existing safe default still applies
    assert flags.new_lead_dialer == SYNTHFLOW


def test_modeflags_built_without_the_new_field_defaults_to_synthflow():
    from app.core.mode_flags import _safe_shadow_defaults

    assert _safe_shadow_defaults().new_lead_dialer == SYNTHFLOW


# ── Dashboard: validation and audit ────────────────────────────────────────────

def _update(flags: dict[str, str], ghl_api_key: str = "set"):
    from app.api.routes.dashboard_v2 import UpdateModeRequest, update_mode

    session = MagicMock()
    session.execute.return_value.fetchone.return_value = None
    with patch("app.config.get_settings", return_value=SimpleNamespace(ghl_api_key=ghl_api_key)), \
         patch("app.core.mode_flags.get_mode_flags", return_value=SimpleNamespace(as_dict=lambda: {})):
        result = update_mode(UpdateModeRequest(flags=flags, reason="test"), {"operator_id": "kes"}, session)
    return session, result


def test_dashboard_accepts_off_and_audits_it():
    session, _ = _update({"new_lead_dialer": " OFF "})
    session.commit.assert_called_once()
    calls = session.execute.call_args_list
    upsert_params = calls[1].args[1]
    assert upsert_params["key"] == "new_lead_dialer" and upsert_params["value"] == "off"
    audit_params = calls[2].args[1]
    assert audit_params["key"] == "new_lead_dialer" and audit_params["by"] == "kes"
    ctx = json.loads(audit_params["ctx"])
    assert ctx["new_value"] == "off" and ctx["old_value"] is None and ctx["reason"] == "test"


def test_dashboard_accepts_synthflow():
    session, _ = _update({"new_lead_dialer": "synthflow"})
    session.commit.assert_called_once()


def test_dashboard_accepts_the_shared_voice_agent_and_audits_it():
    session, _ = _update({"new_lead_dialer": "shared_voice_agent"})
    session.commit.assert_called_once()
    assert session.execute.call_args_list[1].args[1]["value"] == "shared_voice_agent"


def test_dashboard_refuses_the_shared_voice_agent_when_the_ghl_key_is_missing():
    with pytest.raises(HTTPException) as err:
        _update({"new_lead_dialer": "shared_voice_agent"}, ghl_api_key="")
    assert err.value.status_code == 422 and "GHL_API_KEY" in err.value.detail


def test_dashboard_saves_a_valid_canary_list_trimmed():
    session, _ = _update({"new_lead_shared_agent_allowlist": "  +1 959-202-2210, nggGZQByw53cbL8ws9Xg "})
    params = session.execute.call_args_list[1].args[1]
    assert params["key"] == "new_lead_shared_agent_allowlist"
    assert params["value"] == "+1 959-202-2210, nggGZQByw53cbL8ws9Xg"


def test_dashboard_saves_an_empty_canary_list():
    session, _ = _update({"new_lead_shared_agent_allowlist": ""})
    session.commit.assert_called_once()


@pytest.mark.parametrize("bad", ["ab", "a" * 41, "x;DROP TABLE", "+1 959-202-2210, <script>", ",".join(["id" + str(i) + "abc" for i in range(201)])])
def test_dashboard_refuses_a_bad_canary_list_and_writes_nothing(bad):
    from app.api.routes.dashboard_v2 import UpdateModeRequest, update_mode

    session = MagicMock()
    with patch("app.config.get_settings", return_value=SimpleNamespace(ghl_api_key="set")):
        with pytest.raises(HTTPException) as err:
            update_mode(UpdateModeRequest(flags={"new_lead_shared_agent_allowlist": bad}), {"operator_id": "kes"}, session)
    assert err.value.status_code == 422
    session.execute.assert_not_called()


@pytest.mark.parametrize("bad", ["", "ghl", "true"])
def test_dashboard_refuses_unknown_values_and_writes_nothing(bad):
    from app.api.routes.dashboard_v2 import UpdateModeRequest, update_mode

    session = MagicMock()
    with patch("app.config.get_settings", return_value=SimpleNamespace()):
        with pytest.raises(HTTPException) as err:
            update_mode(UpdateModeRequest(flags={"new_lead_dialer": bad}), {"operator_id": "kes"}, session)
    assert err.value.status_code == 422
    session.execute.assert_not_called()
    session.commit.assert_not_called()


# ── Dial time: launch_outbound_call_job ────────────────────────────────────────

def _job(campaign: str | None) -> MagicMock:
    job = MagicMock()
    job.id = str(uuid.uuid4())
    job.entity_type = "lead"
    job.entity_id = "+19592022210"
    payload = {"phone_number": "+19592022210", "contact_id": "+19592022210", "lead_name": "", "correlation_id": "c"}
    if campaign is not None:
        payload["campaign_name"] = campaign
    job.payload_json = payload
    return job


def _flags(dialer: str, shadow: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        system_paused=False, shadow_mode_enabled=shadow,
        outbound_campaigns_paused=False, cold_lead_campaign_paused=False, new_lead_dialer=dialer,
    )


def _run(job: MagicMock, flags: SimpleNamespace, stored_campaign: str | None = None, *, with_cancel: bool = False):
    """Run the job with every collaborator mocked. Returns (release, mark_running, session), plus cancel when asked."""
    from app.worker.jobs import outbound_jobs as oj

    session = MagicMock()
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=session)
    cm.__exit__ = MagicMock(return_value=False)
    with patch.object(oj, "get_settings", return_value=SimpleNamespace(blocked_dial_numbers="")), \
         patch.object(oj, "get_worker_id", return_value="w"), \
         patch.object(oj, "get_sync_session", return_value=cm), \
         patch.object(oj, "claim_job", return_value=job), \
         patch.object(oj, "mark_running") as mark_running, \
         patch.object(oj, "complete_job"), \
         patch.object(oj, "release_job_to_pending") as release, \
         patch.object(oj, "_lead_campaign_name", return_value=stored_campaign), \
         patch.object(oj, "_is_do_not_call", return_value=False), \
         patch("app.core.mode_flags.get_mode_flags", return_value=flags), \
         patch("app.worker.shadow.log_shadow_action"),          patch("app.worker.claim.cancel_job", return_value=True) as cancel:
        oj.launch_outbound_call_job(job.id)
    if with_cancel:
        return release, mark_running, session, cancel
    return release, mark_running, session


def test_off_cancels_a_new_lead_job_never_holds_it_and_places_nothing():
    """2026-12-04: held New Lead calls were re-timed every minute and jammed the call spreader (Cold Lead stalled)."""
    job = _job("New Lead")
    release, mark_running, session, cancel = _run(job, _flags(OFF), with_cancel=True)
    cancel.assert_called_once_with(session, job.id)
    release.assert_not_called()
    mark_running.assert_not_called()
    session.commit.assert_called_once()
    audit = [c.args[0] for c in session.add.call_args_list]
    assert any(getattr(a, "action", "") == "new_lead_call_cancelled" for a in audit)


def test_off_cancels_a_job_whose_payload_has_no_campaign_when_the_lead_is_new_lead():
    job = _job(None)
    release, mark_running, session, cancel = _run(job, _flags(OFF), stored_campaign="New Lead", with_cancel=True)
    cancel.assert_called_once_with(session, job.id)
    release.assert_not_called()
    mark_running.assert_not_called()


def test_off_does_not_touch_cold_lead():
    job = _job("Cold Lead")
    release, mark_running, _, cancel = _run(job, _flags(OFF), with_cancel=True)
    cancel.assert_not_called()
    release.assert_not_called()
    mark_running.assert_called_once()          # reached the normal flow (shadow mode ends it cleanly)


def test_off_does_not_touch_a_job_with_no_campaign_that_is_not_new_lead():
    job = _job(None)
    release, mark_running, _ = _run(job, _flags(OFF), stored_campaign="Cold Lead")
    release.assert_not_called()
    mark_running.assert_called_once()


def test_synthflow_setting_is_todays_behaviour_for_new_lead():
    """Switching New Lead back on resumes dialing: nothing cancelled, nothing held."""
    job = _job("New Lead")
    release, mark_running, _, cancel = _run(job, _flags(SYNTHFLOW), with_cancel=True)
    cancel.assert_not_called()
    release.assert_not_called()
    mark_running.assert_called_once()


def test_flags_without_the_field_behave_like_synthflow():
    """Older code paths and tests build flags without new_lead_dialer; that must not hold or break anything."""
    job = _job("New Lead")
    flags = _flags(SYNTHFLOW)
    del flags.new_lead_dialer
    release, mark_running, _ = _run(job, flags)
    release.assert_not_called()
    mark_running.assert_called_once()
