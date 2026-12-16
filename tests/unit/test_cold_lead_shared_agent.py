"""Spec/57: Cold Lead has its own GHL switch, test list and call wording, independent of New Lead.

No network, no database, no calls: every collaborator is mocked.
"""
from __future__ import annotations

import pytest

from app.core import new_lead_dialer as nld
from app.core import shared_voice_result as svr
from app.core.shared_voice_content import (
    COLD_TEMPLATE_VERSION,
    MAX_FIELD_CHARS,
    TEMPLATE_VERSION,
    build_content,
)
from app.worker.jobs.call_processing import _infer_voice_agent
from tests.unit.test_new_lead_dialer import _flags as off_flags
from tests.unit.test_new_lead_dialer import _job as plain_job
from tests.unit.test_new_lead_dialer import _run as run_off
from tests.unit.test_new_lead_dialer import _update
from tests.unit.test_new_lead_shared_agent_routing import OTHER, PHONE, _job, _run
from tests.unit.test_new_lead_shared_agent_routing import _flags as route_flags

STAFF = "STAFF BLOCK"


def _both(new="synthflow", cold="synthflow", new_list="", cold_list="", shadow=False):
    flags = route_flags(dialer=new, allowlist=new_list, shadow=shadow)
    flags.cold_lead_dialer = cold
    flags.cold_lead_shared_agent_allowlist = cold_list
    return flags


# ── the two switches are independent ───────────────────────────────────────────

@pytest.mark.parametrize("campaign", ["Cold Lead", "Cold_Lead", " cold lead "])
def test_cold_lead_goes_to_ghl_only_with_its_own_switch_and_list(campaign):
    assert nld.dialer_for(_both(cold="shared_voice_agent", cold_list=PHONE), campaign, PHONE) == nld.SHARED_VOICE_AGENT


@pytest.mark.parametrize("flags", [
    _both(new="shared_voice_agent", new_list=PHONE),                       # New Lead's switch and list do nothing here
    _both(cold="shared_voice_agent", cold_list=OTHER),                     # not on the cold list
    _both(cold="synthflow", cold_list=PHONE),
])
def test_cold_lead_otherwise_stays_on_synthflow(flags):
    assert nld.dialer_for(flags, "Cold Lead", PHONE) == nld.SYNTHFLOW


def test_the_cold_switch_does_not_move_new_lead_or_inbound():
    flags = _both(cold="shared_voice_agent", cold_list=PHONE)
    for campaign in ("New Lead", "Inbound", "", None):
        assert nld.dialer_for(flags, campaign, PHONE) == nld.SYNTHFLOW


def test_an_empty_cold_list_means_every_cold_lead_but_new_lead_still_means_nobody():
    flags = _both(new="shared_voice_agent", cold="shared_voice_agent")
    assert nld.dialer_for(flags, "Cold Lead", PHONE) == nld.SHARED_VOICE_AGENT
    assert nld.dialer_for(flags, "Cold Lead", OTHER) == nld.SHARED_VOICE_AGENT
    assert nld.dialer_for(flags, "New Lead", PHONE) == nld.SYNTHFLOW
    assert nld.dialer_for(flags, "Inbound", PHONE) == nld.SYNTHFLOW


def test_with_an_empty_cold_list_the_dial_step_hands_a_cold_lead_to_ghl():
    m = _run(_job(campaign="Cold Lead"), _both(cold="shared_voice_agent"))
    m.handoff.assert_called_once()
    m.synthflow.assert_not_called()


def test_shadow_mode_still_stops_an_all_cold_leads_handoff():
    m = _run(_job(campaign="Cold Lead"), _both(cold="shared_voice_agent", shadow=True))
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()


def test_flags_without_the_cold_settings_mean_synthflow():
    assert nld.dialer_for(route_flags(), "Cold Lead", PHONE) == nld.SYNTHFLOW


# ── dial step ──────────────────────────────────────────────────────────────────

def test_a_listed_cold_lead_is_handed_to_ghl_with_the_cold_wording():
    m = _run(_job(campaign="Cold Lead"), _both(cold="shared_voice_agent", cold_list=PHONE))
    m.handoff.assert_called_once()
    request = m.handoff.call_args.args[3]
    assert request.campaign_name == "Cold Lead"
    assert "earlier interest" in request.purpose
    m.synthflow.assert_not_called()


def test_cold_off_holds_cold_lead_and_leaves_new_lead_alone():
    flags = off_flags("synthflow")
    flags.cold_lead_dialer = "off"
    job = plain_job("Cold Lead")
    release, mark_running, session = run_off(job, flags)
    release.assert_called_once_with(session, job, defer_seconds=60)
    mark_running.assert_not_called()
    release, mark_running, _ = run_off(plain_job("New Lead"), flags)
    release.assert_not_called()


def test_cold_off_holds_a_job_whose_campaign_is_only_on_the_lead():
    flags = off_flags("synthflow")
    flags.cold_lead_dialer = "off"
    release, mark_running, _ = run_off(plain_job(None), flags, stored_campaign="Cold Lead")
    release.assert_called_once()
    mark_running.assert_not_called()


# ── wording and label ──────────────────────────────────────────────────────────

def test_each_campaign_gets_its_own_wording_with_the_same_facts():
    cold = build_content("Cold Lead", STAFF)
    new = build_content("New Lead", STAFF)
    assert cold.version == COLD_TEMPLATE_VERSION and new.version == TEMPLATE_VERSION
    assert cold.facts == new.facts
    assert cold.script != new.script and cold.purpose != new.purpose
    assert STAFF in cold.script and "{{" not in cold.script + cold.facts
    for field in (cold.purpose, cold.organization, cold.script, cold.facts):
        assert 0 < len(field) <= MAX_FIELD_CHARS


def test_cold_script_handles_call_screeners_without_leaving_a_message():
    """Kes 2026-12-16: a screener asking who is calling gets one sentence, the agent waits quietly, re-introduces itself
    when the person comes on, and never leaves a message. Seen live 12-07..12-11: 16 calls where the agent said "I'll stay
    on the line", checked in over the hold and looped on "Am I speaking with ...?"."""
    script = build_content("Cold Lead", "S" * 239).script        # 239 = the live staff block on 2026-12-16
    assert "Call screener" in script
    assert "This is Colaberry's AI assistant, calling about their earlier interest" in script
    assert "do not say you will stay on the line" in script and "do not check in" in script
    assert "Never leave a message." in script
    assert script.index("Call screener") < script.index("1. After the identity check")
    assert len(script) <= MAX_FIELD_CHARS


def test_a_campaign_without_wording_is_refused():
    with pytest.raises(ValueError):
        build_content("Inbound", STAFF)


def test_cold_calls_are_recorded_as_the_cold_lead_agent():
    assert _infer_voice_agent({"Agent": svr.COLD_AGENT_LABEL}) == "ColdLead"
    assert _infer_voice_agent({"Agent": svr.AGENT_LABEL}) == "NewLead"


# ── dashboard ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,value", [
    ("cold_lead_dialer", "shared_voice_agent"), ("cold_lead_dialer", "off"), ("cold_lead_dialer", " Synthflow "),
    ("cold_lead_shared_agent_allowlist", PHONE),
])
def test_dashboard_saves_the_cold_settings(key, value):
    session, _ = _update({key: value})
    session.commit.assert_called_once()
    assert session.execute.call_args_list[1].args[1]["key"] == key


@pytest.mark.parametrize("flags,key", [
    ({"cold_lead_dialer": "ghl"}, "cold_lead_dialer"),
    ({"cold_lead_shared_agent_allowlist": "<x>"}, "cold_lead_shared_agent_allowlist"),
])
def test_dashboard_refuses_bad_cold_values(flags, key):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        _update(flags)
    assert err.value.status_code == 422 and key in err.value.detail
