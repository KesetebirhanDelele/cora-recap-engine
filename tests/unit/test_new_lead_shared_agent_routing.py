"""Spec/57 C3: routing a New Lead call to the GHL shared voice agent at the dial step, behind the canary list.

No network, no database, no calls: every collaborator is mocked. Covers the pure choice (`choose_dialer`, canary list),
the order (every check still wins; shadow mode still wins), and what the job does with each handoff outcome.
"""
from __future__ import annotations

import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.core import new_lead_dialer as nld
from app.services.shared_voice_handoff import HandoffResult

PHONE = "+19592022210"
OTHER = "+15550001111"


# ── choose_dialer and the canary list (pure) ───────────────────────────────────

@pytest.mark.parametrize("raw,expected_len", [
    ("", 0), (" , ,", 0), (None, 0), (5, 0), ("+19592022210", 1), ("+19592022210, nggGZQByw53cbL8ws9Xg", 2),
])
def test_parse_allowlist(raw, expected_len):
    assert len(nld.parse_allowlist(raw)) == expected_len


@pytest.mark.parametrize("entry,lead_id", [
    ("+19592022210", "+19592022210"), ("959-202-2210", "+19592022210"), ("+1 (959) 202-2210", "19592022210"),
    ("nggGZQByw53cbL8ws9Xg", "nggGZQByw53cbL8ws9Xg"),
])
def test_a_lead_matches_the_list_by_phone_in_any_format_or_by_exact_id(entry, lead_id):
    assert nld.lead_on_allowlist(nld.parse_allowlist(entry), lead_id)


def test_a_lead_not_on_the_list_does_not_match_and_ids_are_case_sensitive():
    allow = nld.parse_allowlist("+19592022210, nggGZQByw53cbL8ws9Xg")
    assert not nld.lead_on_allowlist(allow, OTHER)
    assert not nld.lead_on_allowlist(allow, "NGGGZQBYW53CBL8WS9XG")
    assert not nld.lead_on_allowlist(allow, "", None)       # blanks never match


@pytest.mark.parametrize("raw,ok", [
    ("", True), ("+19592022210, nggGZQByw53cbL8ws9Xg", True), ("ab", False), ("x;y;z", False),
    ("a" * 41, False), (",".join(f"id{i}abc" for i in range(201)), False),
])
def test_validate_allowlist(raw, ok):
    assert (nld.validate_allowlist(raw) is None) is ok


def test_cold_lead_and_inbound_always_stay_on_synthflow():
    allow = nld.parse_allowlist(PHONE)
    for campaign in ("Cold Lead", "Cold_Lead", "Inbound", "", None):
        assert nld.choose_dialer("shared_voice_agent", campaign, allow, PHONE) == nld.SYNTHFLOW


def test_new_lead_choices():
    allow = nld.parse_allowlist(PHONE)
    assert nld.choose_dialer("synthflow", "New Lead", allow, PHONE) == nld.SYNTHFLOW
    assert nld.choose_dialer("shared_voice_agent", "New Lead", allow, PHONE) == nld.SHARED_VOICE_AGENT
    assert nld.choose_dialer("shared_voice_agent", "New_Lead", allow, "nobody", PHONE) == nld.SHARED_VOICE_AGENT
    assert nld.choose_dialer("shared_voice_agent", "New Lead", allow, OTHER) == nld.SYNTHFLOW   # not on the list
    assert nld.choose_dialer("off", "New Lead", allow, PHONE) == nld.OFF
    assert nld.choose_dialer("garbage", "New Lead", allow, PHONE) == nld.SYNTHFLOW


def test_an_empty_list_means_nobody_until_c8_flips_the_switch(monkeypatch):
    empty = nld.parse_allowlist("")
    assert nld.ALLOWLIST_EMPTY_MEANS_EVERYONE is False
    assert nld.choose_dialer("shared_voice_agent", "New Lead", empty, PHONE) == nld.SYNTHFLOW
    monkeypatch.setattr(nld, "ALLOWLIST_EMPTY_MEANS_EVERYONE", True)
    assert nld.choose_dialer("shared_voice_agent", "New Lead", empty, PHONE) == nld.SHARED_VOICE_AGENT
    # even then Cold Lead is untouched
    assert nld.choose_dialer("shared_voice_agent", "Cold Lead", empty, PHONE) == nld.SYNTHFLOW


# ── the dial step ──────────────────────────────────────────────────────────────

def _job(campaign="New Lead", phone=PHONE, contact_id=PHONE):
    job = MagicMock()
    job.id = str(uuid.uuid4())
    job.entity_type = "lead"
    job.entity_id = contact_id
    job.payload_json = {"phone_number": phone, "contact_id": contact_id, "campaign_name": campaign,
                        "lead_name": "", "correlation_id": "c"}
    return job


def _flags(dialer="shared_voice_agent", allowlist=PHONE, shadow=False):
    return SimpleNamespace(
        system_paused=False, shadow_mode_enabled=shadow, outbound_campaigns_paused=False,
        cold_lead_campaign_paused=False, new_lead_dialer=dialer, new_lead_shared_agent_allowlist=allowlist,
        ghl_writes_enabled=True,
    )


def _run(job, flags, handoff=None, *, handoff_raises=None, do_not_call=False, preflight=None):
    """Run launch_outbound_call_job all the way to the dial step with every collaborator mocked."""
    from app.services import call_gate
    from app.worker.jobs import outbound_jobs as oj

    session = MagicMock()
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=session)
    cm.__exit__ = MagicMock(return_value=False)
    m = SimpleNamespace(session=session)
    with ExitStack() as st:
        st.enter_context(patch.object(oj, "get_settings", return_value=SimpleNamespace(blocked_dial_numbers="")))
        st.enter_context(patch.object(oj, "get_worker_id", return_value="w"))
        st.enter_context(patch.object(oj, "get_sync_session", return_value=cm))
        st.enter_context(patch.object(oj, "claim_job", return_value=job))
        m.mark_running = st.enter_context(patch.object(oj, "mark_running"))
        m.complete = st.enter_context(patch.object(oj, "complete_job"))
        m.fail = st.enter_context(patch.object(oj, "fail_job"))
        m.release = st.enter_context(patch.object(oj, "release_job_to_pending"))
        m.exception = st.enter_context(patch.object(oj, "create_exception"))
        st.enter_context(patch.object(oj, "_is_do_not_call", return_value=do_not_call))
        st.enter_context(patch.object(oj, "_has_spam_likely_tag", return_value=False))
        st.enter_context(patch.object(oj, "_lead_campaign_name", return_value=None))
        st.enter_context(patch.object(oj, "daily_cap_deferral", return_value=None))
        st.enter_context(patch.object(oj, "_availability_note", return_value=""))
        st.enter_context(patch.object(call_gate, "enabled", return_value=False))
        m.cancel = st.enter_context(patch("app.worker.claim.cancel_job"))
        st.enter_context(patch("app.core.mode_flags.get_mode_flags", return_value=flags))
        st.enter_context(patch("app.core.escalation_guard.check_urgent_unresolved", return_value=None))
        st.enter_context(patch("app.core.attempt_cap.check_attempt_cap", return_value=None))
        st.enter_context(patch("app.core.student_guard.check_is_student", return_value=None))
        st.enter_context(patch("app.core.explorer_guard.check_is_explorer", return_value=None))
        st.enter_context(patch("app.core.campaign_schedule.get_contact_timezone", return_value="America/Chicago"))
        st.enter_context(patch("app.core.campaign_schedule.is_campaign_active", return_value=True))
        st.enter_context(patch("app.worker.shadow.log_shadow_action"))
        m.synthflow = st.enter_context(patch("app.adapters.synthflow.SynthflowClient"))
        st.enter_context(patch("app.adapters.ghl.GHLClient"))
        from app.services.shared_agent_preflight import GO
        m.preflight = st.enter_context(patch("app.services.shared_agent_preflight.check_preflight", return_value=preflight or GO))
        hand = st.enter_context(patch(
            "app.services.shared_voice_handoff.hand_off_call",
            side_effect=handoff_raises, return_value=handoff or HandoffResult("handed_to_ghl", "SVC-1", "gid", [], True),
        ))
        m.handoff = hand
        err = None
        try:
            oj.launch_outbound_call_job(job.id)
        except Exception as exc:       # noqa: BLE001 - some outcomes re-raise on purpose
            err = exc
        m.error = err
    return m


def test_shared_agent_chosen_and_lead_on_the_list_goes_to_ghl_not_synthflow():
    job = _job()
    m = _run(job, _flags())
    m.handoff.assert_called_once()
    _, _, flags_arg, request = m.handoff.call_args.args
    assert request.job_id == job.id and request.contact_id == PHONE and request.phone == PHONE
    assert request.campaign_name == "New Lead" and PHONE not in request.facts + request.script + request.purpose
    m.synthflow.assert_not_called()
    m.complete.assert_called_once()
    assert m.error is None


@pytest.mark.parametrize("flags,job", [
    (_flags(dialer="synthflow"), _job()),
    (_flags(allowlist=""), _job()),                        # empty list = nobody (until C8)
    (_flags(allowlist=OTHER), _job()),                     # lead not on the list
    (_flags(), _job(campaign="Cold Lead")),                # Cold Lead never moves
])
def test_every_other_case_stays_on_synthflow(flags, job):
    m = _run(job, flags)
    m.handoff.assert_not_called()
    m.synthflow.assert_called_once()
    m.complete.assert_called_once()


def test_shadow_mode_still_wins_nothing_is_handed_off():
    m = _run(_job(), _flags(shadow=True))
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()
    m.complete.assert_called_once()                        # the shadow block logs and completes, as before


def test_a_do_not_call_lead_is_never_handed_off():
    m = _run(_job(), _flags(), do_not_call=True)
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()
    m.mark_running.assert_not_called()


def test_off_beats_the_canary_list():
    m = _run(_job(), _flags(dialer="off"))
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()
    m.release.assert_not_called()
    m.cancel.assert_called_once()


# ── what the job does with each outcome ────────────────────────────────────────

def test_handed_off_and_verified_completes_quietly():
    m = _run(_job(), _flags(), HandoffResult("handed_to_ghl", "SVC-1", "gid", [], True))
    m.complete.assert_called_once()
    m.exception.assert_not_called()
    assert m.error is None


def test_readback_mismatch_completes_but_raises_a_critical_exception():
    m = _run(_job(), _flags(), HandoffResult("handed_to_ghl", "SVC-1", "gid", ["readback_mismatch"], False))
    m.complete.assert_called_once()
    assert m.exception.call_args.kwargs["type"] == "shared_voice_readback_mismatch"
    assert m.exception.call_args.kwargs["severity"] == "critical"


def test_already_handed_replay_completes_without_an_exception():
    m = _run(_job(), _flags(), HandoffResult("already_handed", "SVC-1", "gid", [], True))
    m.complete.assert_called_once()
    m.exception.assert_not_called()
    m.synthflow.assert_not_called()


def test_in_progress_releases_the_job_and_never_falls_back_to_synthflow():
    m = _run(_job(), _flags(), HandoffResult("in_progress", "SVC-1", "gid", ["claimed_by_another_worker"]))
    m.release.assert_called_once()
    assert m.release.call_args.kwargs["defer_seconds"] == 60
    m.complete.assert_not_called()
    m.synthflow.assert_not_called()


def test_ghl_writes_not_live_holds_the_job_it_does_not_use_synthflow():
    m = _run(_job(), _flags(), HandoffResult("shadow", reasons=["shadow"]))
    m.release.assert_called_once()
    assert m.release.call_args.kwargs["defer_seconds"] == 300
    m.complete.assert_not_called()
    m.synthflow.assert_not_called()


def test_refused_is_a_visible_warning_and_a_failed_job_without_a_retry():
    m = _run(_job(), _flags(), HandoffResult("refused", reasons=["contact_not_found_by_phone"]))
    assert m.exception.call_args.kwargs["type"] == "shared_voice_handoff_refused"
    assert m.exception.call_args.kwargs["severity"] == "warning"
    m.fail.assert_called_once()
    m.complete.assert_not_called()
    m.synthflow.assert_not_called()
    assert m.error is None


def test_failed_write_is_critical_fails_the_job_and_raises_for_the_queue_to_retry():
    m = _run(_job(), _flags(), HandoffResult("failed", "SVC-1", "gid", ["GHLError:502"]))
    assert m.exception.call_args.kwargs["type"] == "shared_voice_handoff_failed"
    assert m.exception.call_args.kwargs["severity"] == "critical"
    m.fail.assert_called_once()
    assert isinstance(m.error, RuntimeError)
    m.synthflow.assert_not_called()


def test_a_crash_in_the_handoff_is_surfaced_not_lost_and_never_places_a_synthflow_call():
    m = _run(_job(), _flags(), handoff_raises=KeyError("boom"))
    assert m.exception.call_args.kwargs["type"] == "shared_voice_handoff_failed"
    m.fail.assert_called_once()
    assert isinstance(m.error, KeyError)
    m.synthflow.assert_not_called()


def test_no_phone_number_reaches_the_exception_details():
    """The record's entity id is the lead's Cora id (phone-shaped, as for every existing Cora exception); the details
    and error text, which can carry GHL response text, must never hold a number."""
    m = _run(_job(), _flags(), HandoffResult("refused", reasons=["phone_mismatch"]))
    assert PHONE not in str(m.exception.call_args.kwargs["context"])
    m2 = _run(_job(), _flags(), handoff_raises=ValueError(f"bad {PHONE}"))
    assert PHONE not in str(m2.exception.call_args.kwargs["context"])
    assert PHONE not in str(m2.fail.call_args)


def test_a_number_ghl_cannot_dial_is_cancelled_with_its_reason_and_no_alert():
    """Kes 2026-12-04: GHL refuses Canadian and invalid numbers without a trace Cora can read. One cause, many leads:
    recorded per call, never an alert per call."""
    from app.worker.jobs import outbound_jobs as oj

    with patch.object(oj, "_cancel_running_job") as cancel, patch.object(oj, "_record_not_dialable") as record:
        m = _run(_job(), _flags(), HandoffResult("not_dialable", contact_id="gid",
                                                 reasons=["phone_outside_callable_countries:CA"]))
    cancel.assert_called_once()
    assert record.call_args.args[3] == ["phone_outside_callable_countries:CA"]
    m.exception.assert_not_called()
    m.fail.assert_not_called()
    m.complete.assert_not_called()
    m.release.assert_not_called()
    assert m.error is None


def test_the_handoff_is_told_which_countries_ghl_may_call():
    m = _run(_job(), _flags())
    regions = m.handoff.call_args.kwargs["callable_regions"]
    assert isinstance(regions, frozenset) and "US" in regions
