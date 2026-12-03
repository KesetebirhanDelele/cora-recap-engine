"""Spec/57: GHL shared voice agent calls are judged on what the LEAD said.

Found on the first real test call (2026-12-03): the agent's opening line ("You can say 'stop calling' at any time")
made Cora label the call do-not-call although the person never asked. Synthflow calls must behave exactly as before.

No network, no database server: pure detector tests plus the analysis job on an in-memory SQLite database.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.intent_detection import detect_intent, lead_words
from app.models.base import Base
from app.models.call_event import CallEvent
from app.models.lead_state import LeadState
from app.models.scheduled_job import ScheduledJob

# The real first test call (as GHL recorded it), 2026-12-03.
CALL_ONE = (
    'bot:Hi Kes, this is Colaberry\'s AI assistant. You can say "stop calling" at any time. \n'
    "human:Hi. This is Gus. \n"
    "bot:Sorry, I have the wrong number. Goodbye. \n"
    "human:No. This is because you dialed the correct number. \n"
    "bot:Thanks for letting me know. I'll end the call now. Take care. "
)
# Part of the real booking call: the agent's lines wrap over unlabelled lines.
BOOKING_CALL = (
    'bot:Hi Kes, this is Colaberry\'s AI assistant. You can say "stop calling" at any time.\n'
    "human:Yes. I'm interested in learning more about the AI course \n"
    "bot:Great, thanks for confirming! I'm following up on your recent interest.\n"
    "Here's a quick overview: it's a twelve-week online program, \n"
    "human:So I need two follow ups. One with Rose regarding admissions \n"
    "human:And I'm I also have some problem with my account, so I need support. \n"
    "bot:Your support appointment is all set for Friday, December 4th at four thirty AM. \n"
    "human:Yes. I was actually hoping to speak with with Rose right now. \n"
    "bot:Let me transfer \n"
    "bot:you to a human. Please hold on."
)
OPENING = 'bot:Hi Kes, this is Colaberry\'s AI assistant. You can say "stop calling" at any time.'


def intent(transcript, **kw):
    found = detect_intent(transcript, **kw)
    return None if found is None else found["intent"]


# ── the lead's words ───────────────────────────────────────────────────────────

def test_lead_words_takes_only_the_person_and_follows_wrapped_lines():
    t = "bot:Please stop\ncalling me is what you can say\nhuman:I would like\nthe evening class\nbot:Sure, 4:30 works\nand more"
    assert lead_words(t) == "I would like the evening class"


@pytest.mark.parametrize("t", ["", None, OPENING, "just plain text without labels: stop calling"])
def test_lead_words_is_empty_when_the_person_said_nothing_labelled(t):
    assert lead_words(t) == ""


# ── the bug ────────────────────────────────────────────────────────────────────

def test_without_the_flag_the_real_call_is_still_labelled_as_before():
    """Documents today's behaviour, which Synthflow calls keep."""
    assert intent(CALL_ONE) == "do_not_call"


@pytest.mark.parametrize("transcript", [CALL_ONE, BOOKING_CALL, OPENING + "\nhuman:Yes, this is Kes, go on please."])
def test_the_agents_opening_line_never_opts_a_lead_out(transcript):
    assert intent(transcript, lead_words_only=True) != "do_not_call"


def test_an_opening_with_no_reply_is_not_an_opt_out():
    assert intent(OPENING + "\nbot:Hi, just checking in, am I speaking with Kes?", lead_words_only=True) != "do_not_call"


@pytest.mark.parametrize("said", [
    "human:Please stop calling me.",
    "human:Stop calling.",
    "human:Do not call me again.",
    "human:Please stop \ncalling me.",            # the person's sentence wrapped over two lines
    "human:Remove me from your list.",
])
def test_a_real_request_to_stop_is_still_caught(said):
    assert intent(f"{OPENING}\n{said}\nbot:I understand, goodbye.", lead_words_only=True) == "do_not_call"


def test_the_agent_saying_wrong_number_is_not_the_person_saying_it():
    t = OPENING + "\nhuman:Hello, who is this please and why are you ringing me today?\nbot:Sorry, I have the wrong number. Goodbye."
    assert intent(t, lead_words_only=True) != "wrong_number"
    assert intent(OPENING + "\nhuman:You have the wrong number.\nbot:Sorry.", lead_words_only=True) == "wrong_number"


def test_the_flag_off_is_byte_for_byte_todays_result():
    for t in (CALL_ONE, BOOKING_CALL, "bot:Hi\nhuman:Please call me back tomorrow at 3 pm.", "bot:Hi\nhuman:Not interested."):
        assert detect_intent(t) == detect_intent(t, lead_words_only=False)


def test_a_callback_the_person_asks_for_is_still_found():
    t = OPENING + "\nhuman:Please call me back tomorrow at 3 pm, I am driving right now.\nbot:Sure."
    assert intent(t, lead_words_only=True) in ("callback_with_time", "callback_request")


# ── which calls get the rule ───────────────────────────────────────────────────

def test_only_calls_tagged_by_the_shared_agent_reader_use_the_rule():
    from app.worker.jobs.ai_jobs import _is_shared_voice_call

    assert _is_shared_voice_call(MagicMock(raw_payload_json={"dialer": "shared_voice_agent"}))
    for payload in (None, {}, {"dialer": "synthflow"}, {"Agent": "Cora Outbound NewLead Completed Call"}, "text"):
        assert not _is_shared_voice_call(MagicMock(raw_payload_json=payload))
    assert not _is_shared_voice_call(None)


# ── through the analysis job ───────────────────────────────────────────────────

@pytest.fixture
def session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


def run_analysis(session, payload: dict, transcript: str):
    """Run run_call_analysis with the real detector; return (handle_intent mock, opt-out mock, the call event)."""
    from app.worker.jobs.ai_jobs import run_call_analysis

    now = datetime.now(tz=timezone.utc)
    phone, call_id = "+15550007777", str(uuid.uuid4())
    session.add(LeadState(id=str(uuid.uuid4()), contact_id=phone, normalized_phone=phone, campaign_name="New Lead",
                          status="active", version=0, created_at=now, updated_at=now))
    event = CallEvent(id=str(uuid.uuid4()), call_id=call_id, contact_id=phone, status="completed", direction="outbound",
                      transcript=transcript, duration_seconds=27, raw_payload_json=payload,
                      dedupe_key=f"{call_id}:process_call_event", created_at=now)
    session.add(event)
    job = ScheduledJob(id=str(uuid.uuid4()), job_type="run_call_analysis", entity_type="call", entity_id=call_id,
                       status="claimed", run_at=now, version=0, created_at=now, updated_at=now,
                       payload_json={"call_id": call_id, "contact_id": phone, "call_event_id": event.id, "campaign_name": "New Lead"})
    session.add(job)
    session.flush()
    analysis = MagicMock(model_used="m", prompt_family="t", prompt_version="v1", raw={})
    summary = MagicMock(student_summary="s", summary_offered=True, model_used="m", prompt_family="t", prompt_version="v1")
    flags = MagicMock(system_paused=False, outbound_campaigns_paused=False, cold_lead_campaign_paused=False)
    with patch("app.worker.jobs.ai_jobs.claim_job", return_value=job), \
         patch("app.worker.jobs.ai_jobs.mark_running"), patch("app.worker.jobs.ai_jobs.complete_job"), \
         patch("app.worker.jobs.ai_jobs.get_worker_id", return_value="w"), \
         patch("app.worker.jobs.ai_jobs.get_settings", return_value=MagicMock(task_create_on_completed_call=False,
                                                                               enable_student_summary_writeback=False)), \
         patch("app.core.mode_flags.get_mode_flags", return_value=flags), \
         patch("app.adapters.openai_client.OpenAIClient"), \
         patch("app.services.ai.generate_call_analysis", return_value=analysis), \
         patch("app.services.ai.generate_student_summary", return_value=summary), \
         patch("app.services.ai.detect_consent", return_value=MagicMock(consent="NO")), \
         patch("app.core.intent_actions.handle_intent") as handle, \
         patch("app.services.optout.handle_call") as optout, \
         patch("app.core.campaigns.evaluate_campaign_switch", return_value=None), \
         patch("app.worker.jobs.ai_jobs._schedule_update_lead_state"), \
         patch("app.worker.jobs.ai_jobs.get_sync_session") as ctx:
        ctx.return_value.__enter__ = lambda _: session
        ctx.return_value.__exit__ = MagicMock(return_value=False)
        run_call_analysis(job.id)
    return handle, optout, event


def handled(handle):
    return [c.kwargs["intent_result"]["intent"] for c in handle.call_args_list]


def test_the_job_does_not_opt_out_a_shared_agent_call_for_the_agents_own_words(session):
    handle, optout, event = run_analysis(session, {"dialer": "shared_voice_agent"}, CALL_ONE)
    assert "do_not_call" not in handled(handle) and event.detected_intent != "do_not_call"
    optout.assert_not_called()


def test_the_job_still_opts_out_a_shared_agent_lead_who_asks(session):
    handle, optout, event = run_analysis(session, {"dialer": "shared_voice_agent"}, OPENING + "\nhuman:Please stop calling me.")
    assert handled(handle) == ["do_not_call"] and event.detected_intent == "do_not_call"
    optout.assert_called_once()


def test_the_job_treats_a_synthflow_call_exactly_as_before(session):
    handle, optout, event = run_analysis(session, {"Agent": "Cora Outbound NewLead Completed Call"}, CALL_ONE)
    assert handled(handle) == ["do_not_call"] and event.detected_intent == "do_not_call"
    optout.assert_called_once()
