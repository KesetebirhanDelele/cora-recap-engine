"""Spec/57 C6: reading the result of a call handed to the GHL shared voice agent, and feeding Cora's normal processing.

No network, no real GHL, no calls: a fake GHL client and an in-memory SQLite database.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core import shared_voice_result as svr
from app.models.base import Base
from app.models.scheduled_job import ScheduledJob
from app.models.shared_voice_handoff import SharedVoiceHandoff
from app.services import shared_voice_ingest as ing
from app.services.shared_voice_handoff import HandoffRequest, hand_off_call

CORA_ID = "+19592022210"          # Cora's lead id is phone-shaped
GHL_ID = "nggGZQByw53cbL8ws9Xg"
AGENT = "6b039903795bad597568a7ca"
OTHER_AGENT = "6ac01cf1c3f750053ed53d60"
T0 = datetime(2026, 12, 2, 15, 0, 0, tzinfo=timezone.utc)

VOICEMAIL = ("bot: Hi Kes, this is Colaberry's AI assistant. You can say stop calling at any\n"
             "human: Record your message after the tone.\nbot: Sorry, I didn't catch that.")
CONVERSATION = ("bot: Hi Kes, this is an AI assistant calling on behalf of Colaberry. Am I speaking with Kes?\n"
                "human: Yes, this is Kes.\nbot: Great. A team member will follow up with you.\nhuman: Okay thanks, bye.")


def log(lid="L1", created=T0 + timedelta(minutes=4), agent=AGENT, transcript=CONVERSATION, duration=42, **kw):
    base = {"id": lid, "createdAt": created.isoformat().replace("+00:00", "Z"), "agentId": agent,
            "transcript": transcript, "duration": duration, "summary": "Short call.", "executedCallActions": None}
    base.update(kw)
    return base


# ── pure ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("attempt,expected", [(0, 180), (1, 300), (5, 3600), (6, 3600), (50, 3600), (-1, 180)])
def test_next_delay(attempt, expected):
    assert svr.next_delay_seconds(attempt) == expected


def test_find_call_log_takes_the_earliest_after_the_write():
    logs = [log("late", T0 + timedelta(hours=1)), log("early", T0 + timedelta(minutes=2)), log("mid", T0 + timedelta(minutes=30))]
    assert svr.find_call_log(logs, since=T0)["id"] == "early"


def test_find_call_log_ignores_calls_before_the_write_but_allows_clock_slack():
    assert svr.find_call_log([log("old", T0 - timedelta(hours=3))], since=T0) is None
    assert svr.find_call_log([log("edge", T0 - timedelta(seconds=3))], since=T0)["id"] == "edge"
    assert svr.find_call_log([log("edge", T0 - timedelta(seconds=30))], since=T0) is None


def test_find_call_log_skips_taken_ids_and_other_agents():
    logs = [log("a", T0 + timedelta(minutes=1), agent=OTHER_AGENT), log("b", T0 + timedelta(minutes=2)),
            log("c", T0 + timedelta(minutes=3))]
    assert svr.find_call_log(logs, since=T0, agent_id=AGENT, taken_ids={"b"})["id"] == "c"
    assert svr.find_call_log(logs, since=T0, agent_id=AGENT)["id"] == "b"
    assert svr.find_call_log(logs, since=T0)["id"] == "a"            # no agent filter configured


def test_find_call_log_tolerates_bad_rows_and_a_naive_since():
    logs = [{"id": "x", "createdAt": "garbage"}, {"createdAt": T0.isoformat()}, {}, log("ok", T0 + timedelta(minutes=1))]
    assert svr.find_call_log(logs, since=T0.replace(tzinfo=None))["id"] == "ok"
    assert svr.find_call_log([], since=T0) is None


@pytest.mark.parametrize("transcript,duration,expected", [
    (VOICEMAIL, 16, ("voicemail", "voicemail")),
    (CONVERSATION, 42, ("completed", "")),
    ("", 0, ("no-answer", "")),
    (None, 30, ("no-answer", "")),
    ("bot: Hi Kes, this is an AI assistant.", 4, ("voicemail", "voicemail")), # only the agent spoke, short: hung up on voicemail
    ("bot: Hi Sam, this is Colaberry's AI assistant. Am I speaking with Sam?", 25, ("voicemail", "voicemail")),
    ("bot: Hi Sam, this is an AI assistant.", 26, ("voicemail", "voicemail")),   # silent at any length (2026-12-08)
    # shapes of real shared agent calls, 2026-12-03 (names and numbers replaced)
    ("human:Please try your \nbot:Hi Sam, this is \nhuman:call again later. Goodbye. \nbot:No \n", 5, ("voicemail", "voicemail")),
    ("bot:Hi Sam, this is \nhuman:Yet. Please try your call again later. Goodbye. \nbot:No problem \n", 5, ("voicemail", "voicemail")),
    ("bot:Hi Sam \nhuman:Will try to connect you. \n", 2, ("voicemail", "voicemail")),
    ("bot:Hi Sam, this \nhuman:For five five five zero one zero zero one nine nine. \n", 7, ("voicemail", "voicemail")),
    ("bot:Hi Sam, this is \nhuman:Please leave \nbot:Colaberry's AI \nhuman:your message for \n", 4, ("voicemail", "voicemail")),
    ("bot:Hi Sam, \nhuman:If this person is available. \nbot:Yes, I'm here. Am I speaking with Sam?\nhuman:Thanks, Rica. \n"
     "bot:Just checking in \nhuman:Please stay on the line. \nbot:I'm still here.\nbot:Are you still there?\n"
     "human:I'm sorry. This person is not available. If you would like to leave an additional message. \n", 43, ("voicemail", "voicemail")),
    # real shapes, 2026-12-04 (names replaced): screener only, "not available" recording, payment line
    ("bot:Hi \nhuman:See if this person is available. \nbot:I'm here! \nhuman:Thanks, \nbot:Hi Sam \nhuman:Alex. Please stay on the line. \n"
     "bot:I'm still here. \nhuman:I'm sorry. This person is not available. If you would like to leave an additional message, \n", 44, ("voicemail", "voicemail")),
    ("bot:Hi Sam, \nhuman:Trying to reach is not available. \n", 2, ("voicemail", "voicemail")),
    ("bot:Hi \nhuman:Billing office. This call may be recorded for quality and training purposes. \n"
     "human:If you'd like to make a payment using an automated system, \n", 8, ("voicemail", "voicemail")),
    ("bot:Hi \nhuman:If you record your name and reason for calling, I'll see if this person is available. \n", 12, ("voicemail", "voicemail")),
    # the screener put the real person on: a conversation, never voicemail
    ("bot:Hi \nhuman:see if this person is available. \nbot:Am I speaking with Sam?\nhuman:Thanks, Sam. Please stay on the line. \n"
     "bot:Are you still there?\nhuman:Hello? \nhuman:Yes. How can I help you? \nbot:I'm an AI assistant. \nhuman:What is the cost? \n"
     "bot:Free to start. \nhuman:Okay. Not interested at this time.\n", 146, ("completed", "")),
    ("bot:Hi \nhuman:If you record your name and reason for calling, I'll see if this person is available. \n"
     "bot:This is Colaberry. \nhuman:Stop calling me. \n", 30, ("completed", "")),
    ("bot:Hi \nhuman:See if this person is available. \nbot:Sam? \nhuman:Thanks, no. \n", 15, ("completed", "")),
    ("bot:Hi \nhuman:The person you're trying to reach is not available. This is Pat, who is calling? \n", 12, ("completed", "")),
    ("bot:Hi \nhuman:I tried to make a payment using your automated system. It failed. \n", 20, ("completed", "")),
    # a person, however briefly, is never voicemail
    ("bot:Hi Sam \nhuman:Please stay on the line, I will get Sam. \n", 15, ("completed", "")),
    ("bot:Hi Sam \nhuman:Sam is not available, who is this? \n", 12, ("completed", "")),
    ("bot:Hi Sam \nhuman:Hello? \n", 4, ("completed", "")),
    ("bot:Hi Sam \nhuman:Stop calling me. \n", 5, ("completed", "")),
    ("bot:Hi Sam \nhuman:Can you call again later? \n", 6, ("completed", "")),
    ("bot:Hi Sam \nhuman:Please try me later. \n", 6, ("completed", "")),
    ("bot:Hi Sam \nhuman:One. \n", 6, ("completed", "")),
    ("bot:Hi Sam \nhuman:Hi. This is Gus. \nbot:Sorry, wrong number. \nhuman:No, you dialed the correct number. \n", 27, ("completed", "")),
    ("bot:Hi Sam \nhuman:My number is five five five zero one zero zero, call me tomorrow. \n", 20, ("completed", "")),
    ("bot: Hi Kes, this is an AI assistant. A team member will follow up.", 65, ("voicemail", "voicemail")),  # talked into a mailbox
    ("plain text without speaker labels", 20, ("completed", "")),
    ("human: Please leave a message after the beep.", 12, ("voicemail", "voicemail")),
    ("human: I can't come to the phone right now.", 9, ("voicemail", "voicemail")),
])
def test_classify_call(transcript, duration, expected):
    assert svr.classify_call(transcript, duration) == expected


def _call(said: str) -> str:
    """A shared agent transcript in which the person's side said `said` (the agent's lines interleave as in real calls)."""
    return "bot:Hi Sam, this is \nhuman:" + said + " \nbot:Colaberry \n"


# Real shapes, week of 2026-12-07 (names and numbers replaced): cut-off greetings the agent hung up on, all of which
# were read as a person answering and the lead marked cold (spec/57 correction 2026-12-08).
@pytest.mark.parametrize("said,duration", [
    ("Four seven", 2), ("Five six nine", 3), ("Two zero five five", 3), ("For two one four five one six", 4),
    ("Message for five five five zero one zero zero.", 6), ("Or six one eight six seven one three three eight one.", 6),
    ("Message for Sam.", 4), ("Message for Sam Lee.", 2), ("Your message for", 2), ("a message.", 2),
    ("me a message. Thank you.", 2), ("Not available. At the tone,", 3), ("To reach is not available.", 2),
    ("Is not available.", 2), ("Reach is not available.", 2), ("You reached is not available.", 2),
    ("I'm an AI assistant recording this call for the person you're trying to reach.", 5), ("zero six eight two six not available.", 5), ("Person is available.", 11),
    ("get back to you as soon as possible.", 2), ("one one nine zero seven can't your call now.", 6),
    ("That hasn't been set up yet. Goodbye.", 5), ("Sorry. I didn't make it to the phone.", 5),
    ("Bye bye. After leaving a message, you can hang up or press pound for more options.", 7),
    ("eight. To replay your message, press one.", 34), ("We are sorry. There is no one available to take your call.", 24),
    ("Is available. Thanks, Sam. Please stay on the line. I'm sorry. This person is not available. "
     "If you would like to leave an additional message,", 41),
    ("your name and reason for calling. I'll see if this person is available. Thanks, Sam. Please stay on the line. "
     "I'm sorry. This person is not available. If you would like to leave an additional message,", 48),
])
def test_cut_off_greetings_and_screeners_are_voicemail(said, duration):
    assert svr.classify_call(_call(said), duration) == ("voicemail", "voicemail")


# Real people from the same week: one sentence a person says keeps the call a conversation.
@pytest.mark.parametrize("said,duration", [
    ("See if this person is available. Thanks. Please stay on the line. Hello? Yes.", 31),
    ("Thanks. Please stay on the line. Hello? Yeah. Who is this? Yes.", 48),
    ("Is available. Thanks, Sam. Please stay on the line. Hello? Yes. I'm fine.", 60),
    ("Yes. Yeah. Please. Sure.", 61), ("Who is this?", 70), ("Stop calling me anytime.", 21),
    ("Yes. Speaking. I'm good. Can you please explain the course? In detail?", 93),
    ("Person is available. Thanks. Please stay on the line. Hello? Why you doing that?", 109),
    ("So I will call you later. Bye.", 11), ("Four seven, call me back on that.", 6),
    ("Message for Sam? He is not here, who is this?", 8), ("Thanks, bye.", 3),
])
def test_a_person_among_screener_or_greeting_words_is_a_conversation(said, duration):
    assert svr.classify_call(_call(said), duration) == ("completed", "")


# Real shapes of 2026-12-08 (names and numbers replaced): 18 more false pickups, each read as a person answering.
@pytest.mark.parametrize("said,duration", [
    ("Two. To replay your message, press one. To continue recording,", 33),        # a stray scrap no longer hides it
    ("for To replay your message, press one. To continue recording,", 35),
    ("Recording, you may hang up.", 2),
    ("known as Sam. Please leave a brief and detailed message and he'll get back to you as soon as possible.", 7),
    ("Assistant recording this call for the person you're trying to reach. Please say who you are and why you're "
     "calling. Thank you. Please hold.", 27),
    ("This call for the person you're trying to reach. Please say who you are and why you're calling.", 6),
    ("For the person you're trying to reach.", 2),
    ("Recording this call for the person you're trying to reach. Please say who you are and why you're calling. "
     "Thank you. Please hold while I connect you.", 24),
    ("To reach. I try to connect you, can I ask what you're calling about? Okay. Let me try to get the person you're "
     "trying to reach on the line. Sorry. But they're not able to take the call. I already shared a conversation. "
     "But if you'd like to add anything else, please feel free to do so now. Okay. Got it. Have a great", 70),
    ("See if this person is available. Thank", 12),                                  # cut-off "Thank you"
    ("I'm not at my phone right now.", 2), ("Answer the phone right now.", 2),
    ("five five five zero one zero is currently unavailable.", 6), ("Lee, and I'm unavailable.", 3),
    ("for Sam Lee.", 20), ("Pitch, and I will get back with you all. You, and have a blessed day.", 105),
    ("Homes you will love. Please note that this call may be recorded for quality assurance. If you are a new caller, "
     "please press one.", 15),
    ("(unintelligible audio)", 15),                                                  # nothing understood: keep the retry
    ("Right now. But if you leave your name, your number, and why you're calling,", 5),   # a greeting, not a screener
])
def test_more_greetings_screeners_and_menus_are_voicemail(said, duration):
    assert svr.classify_call(_call(said), duration) == ("voicemail", "voicemail")


# Must stay a conversation: a refusal is never relabelled, and a short reply a person may have given is not guessed at.
@pytest.mark.parametrize("said,duration", [
    ("Stop calling.", 14), ("You got the wrong number. Stop calling.", 15),
    ("Please leave a brief message. Stop calling me.", 9),                          # a refusal beats machine wording
    ("Recording this call for the person you're trying to reach. Please say who you are and why you're calling. "
     "Not interested.", 20),
    ("Who's calling? Speaking. Not interested for now.", 43),
    ("See if this person is available. Thanks, Sam. Please stay on the line. Hello?", 38),
    ("Speaking.", 22), ("This is Sam.", 23), ("Goodbye.", 4), ("For sure.", 5), ("for real, who is this?", 6),
    ("Okay.", 4), ("I'll get back to you. Who is this?", 9), ("(unintelligible audio) Yes, who is this?", 12),
])
def test_refusals_and_short_replies_stay_a_conversation(said, duration):
    assert svr.classify_call(_call(said), duration) == ("completed", "")



@pytest.mark.parametrize("said,expected", [
    ("(unintelligible audio)", True), ("(Unintelligible)", True), ("unintelligible", True),
    ("(unintelligible audio). (unintelligible) ... (unintelligible audio)?", True),
    ("(unintelligible audio) Yes.", False), ("Hello? (unintelligible)", False),
    ("(unintelligible audio)_", False),          # "_" is a word character: same as the old pattern
    ("Okay.", False), ("", False), ("...", False),
])
def test_unintelligible_only_matches_the_old_rule(said, expected):
    assert svr._unintelligible_only(said) is expected


@pytest.mark.parametrize("tail,expected", [(" Yes.", "completed"), ("", "voicemail")])
def test_many_unintelligible_markers_are_classified_fast(tail, expected):
    # Real call 2026-12-17: 5 minutes, the person side was 28 markers and one word. The old pattern took longer than the
    # reader's 3-minute limit on it (12 markers already took 6 s), so the call result never reached Cora.
    said = " ".join(["(unintelligible audio)."] * 14 + ["(unintelligible)"] * 14) + tail
    started = time.perf_counter()
    assert svr.classify_call(_call(said), 313) == (expected, expected if expected == "voicemail" else "")
    assert time.perf_counter() - started < 1.0


def test_a_long_real_conversation_that_mentions_a_message_is_not_voicemail():
    t = "bot: Hi.\nhuman: " + "I would like to leave a message for my manager about the schedule and ask many things. " * 6
    assert svr.classify_call(t, 120)[0] == "completed"      # the greeting rule only trusts SHORT person-side text


def test_payload_shape_and_compatibility_with_the_existing_call_pipeline():
    from app.api.routes.webhooks import normalize_synthflow_payload
    from app.worker.jobs.call_processing import _infer_voice_agent, normalize_synthflow_outcome

    payload = svr.build_call_payload(log(executedCallActions=[{"actionType": "CALL_TRANSFER"}]), cora_contact_id=CORA_ID,
                                     ghl_contact_id=GHL_ID, reference="SVC-1")
    assert payload["call_id"] == "L1" and payload["contact_id"] == CORA_ID and payload["ghl_contact_id"] == GHL_ID
    assert payload["direction"] == "outbound" and payload["campaign_name"] == "New Lead"
    assert payload["transcript"] == CONVERSATION and payload["duration"] == payload["duration_seconds"] == 42
    assert payload["model_id"] == AGENT and payload["dialer"] == "shared_voice_agent"
    assert payload["handoff_reference"] == "SVC-1"
    assert "executed_actions" not in payload                                      # Synthflow's shape; GHL's differs (C7)
    assert payload["ghl_executed_call_actions"] == [{"actionType": "CALL_TRANSFER"}]
    # The existing intake leaves our fields as they are and reads the same status and agent:
    normalised = normalize_synthflow_payload(payload)
    assert normalised["call_id"] == "L1" and normalised["contact_id"] == CORA_ID and normalised["campaign_name"] == "New Lead"
    assert normalize_synthflow_outcome(normalised) == "completed"
    assert _infer_voice_agent(normalised) == "NewLead"


def test_voicemail_payload_routes_to_the_voicemail_path():
    from app.worker.jobs.call_processing import VOICEMAIL_STATUSES, normalize_synthflow_outcome

    p = svr.build_call_payload(log(transcript=VOICEMAIL, duration=16), cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R")
    assert normalize_synthflow_outcome(p) in VOICEMAIL_STATUSES and p["end_call_reason"] == "voicemail"


# ── database ───────────────────────────────────────────────────────────────────

class FakeGhl:
    def __init__(self, logs=None, error=None):
        self.logs, self.error, self.calls = list(logs or []), error, []

    def list_voice_call_logs(self, page=1, page_size=25, contact_id=None):
        self.calls.append(contact_id)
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


def seed(session, job_id="job-1", *, status="handed_to_ghl", written=T0, ghl_call_id=None, contact=GHL_ID, cora=CORA_ID):
    now = datetime.now(timezone.utc)
    session.add(ScheduledJob(id=job_id, job_type="launch_outbound_call", entity_type="lead", entity_id=cora, run_at=now,
                             status="completed", payload_json={"contact_id": cora, "phone_number": cora, "campaign_name": "New Lead"},
                             version=0, created_at=now, updated_at=now))
    session.add(SharedVoiceHandoff(id=str(uuid.uuid4()), job_id=job_id, reference=f"SVC-{job_id}", contact_id=contact,
                                   campaign_name="New Lead", status=status, written_at=written, ghl_call_id=ghl_call_id))
    session.commit()


def jobs(session, job_type):
    return session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == job_type)).all()


def row(session, job_id="job-1"):
    return session.scalars(select(SharedVoiceHandoff).where(SharedVoiceHandoff.job_id == job_id)).one()


def run(session, ghl, *, now=T0 + timedelta(minutes=5), attempt=0, agent_id=AGENT, job_id="job-1"):
    return ing.ingest_handoff_result(session, ghl, job_id, now=now, attempt=attempt, agent_id=agent_id)


def test_the_call_log_is_attached_once_and_processing_is_scheduled_once(session):
    seed(session)
    ghl = FakeGhl([log()])
    out = run(session, ghl)
    assert out.status == "ingested" and out.call_id == "L1" and ghl.calls == [GHL_ID]
    assert row(session).ghl_call_id == "L1" and row(session).result_at is not None
    (job,) = jobs(session, "process_call_event")
    assert job.entity_id == "L1" and job.payload_json["contact_id"] == CORA_ID
    assert job.payload_json["call_status"] == "completed" and job.payload_json["handoff_reference"] == "SVC-job-1"
    again = run(session, ghl)
    assert again.status == "already" and len(jobs(session, "process_call_event")) == 1


def test_no_call_log_yet_means_wait_and_look_again(session):
    seed(session)
    out = run(session, FakeGhl([]), attempt=2)
    assert out.status == "waiting" and out.delay_seconds == svr.next_delay_seconds(2) and out.reasons == ["no_call_log_yet"]
    assert jobs(session, "process_call_event") == []


def test_a_call_that_arrives_a_day_late_is_still_read(session):
    seed(session)
    late = log("late", T0 + timedelta(hours=22))
    assert run(session, FakeGhl([late]), now=T0 + timedelta(hours=23)).status == "ingested"


def test_after_36_hours_with_no_call_it_gives_up_once_with_a_code(session):
    seed(session)
    out = run(session, FakeGhl([]), now=T0 + timedelta(hours=37))
    assert out.status == "gave_up" and out.reasons == ["no_call_result_36h"]
    assert row(session).error == "no_call_result_36h" and jobs(session, "process_call_event") == []


def test_a_ghl_read_error_is_not_no_call_it_waits_and_only_gives_up_after_36_hours(session):
    seed(session)
    err = GHLError("boom", status_code=502)
    soon = run(session, FakeGhl(error=err), now=T0 + timedelta(minutes=5))
    assert soon.status == "waiting" and soon.reasons == ["GHLError:502"]
    late = run(session, FakeGhl(error=err), now=T0 + timedelta(hours=40))
    assert late.status == "gave_up" and late.reasons == ["GHLError:502_36h"]


def test_a_call_before_the_write_and_another_agents_call_are_not_this_handoff(session):
    seed(session)
    logs = [log("before", T0 - timedelta(hours=5)), log("interview", T0 + timedelta(minutes=3), agent=OTHER_AGENT)]
    assert run(session, FakeGhl(logs)).status == "waiting"


def test_two_handoffs_for_one_contact_each_take_their_own_call_log(session):
    seed(session, "job-1", written=T0)
    seed(session, "job-2", written=T0 + timedelta(hours=26))
    logs = [log("first", T0 + timedelta(minutes=3)), log("second", T0 + timedelta(hours=26, minutes=3))]
    assert run(session, FakeGhl(logs), now=T0 + timedelta(hours=27), job_id="job-2").call_id == "second"
    assert run(session, FakeGhl(logs), now=T0 + timedelta(hours=27), job_id="job-1").call_id == "first"
    assert {r.ghl_call_id for r in session.scalars(select(SharedVoiceHandoff))} == {"first", "second"}


def test_two_handoffs_minutes_apart_do_not_fight_over_the_same_call_log(session):
    """Both calls are after both writes; the second handoff must skip the call log the first one already took."""
    seed(session, "job-1", written=T0)
    seed(session, "job-2", written=T0 + timedelta(minutes=1))
    logs = [log("A", T0 + timedelta(minutes=3)), log("B", T0 + timedelta(minutes=10))]
    now = T0 + timedelta(minutes=15)
    assert run(session, FakeGhl(logs), now=now, job_id="job-1").call_id == "A"
    second = run(session, FakeGhl(logs), now=now, job_id="job-2")
    assert second.status == "ingested" and second.call_id == "B"


def test_losing_the_call_log_to_another_reader_changes_nothing(session):
    seed(session)
    with patch.object(session, "commit", side_effect=IntegrityError("x", {}, Exception("dup"))):
        out = run(session, FakeGhl([log()]))
    assert out.status == "waiting" and out.reasons == ["call_log_taken"]
    session.expire_all()
    assert row(session).ghl_call_id is None and jobs(session, "process_call_event") == []


@pytest.mark.parametrize("status,expected", [("pending", "not_handed"), ("failed", "not_handed")])
def test_only_handed_off_calls_are_read(session, status, expected):
    seed(session, status=status)
    assert run(session, FakeGhl([log()])).status == expected


def test_an_unknown_handoff_is_reported_not_crashed(session):
    assert run(session, FakeGhl([log()]), job_id="nope").status == "missing_handoff"


def test_a_missing_dial_job_falls_back_to_the_ghl_contact_id(session):
    seed(session)
    session.delete(session.get(ScheduledJob, "job-1"))
    session.commit()
    run(session, FakeGhl([log()]))
    assert jobs(session, "process_call_event")[0].payload_json["contact_id"] == GHL_ID


def test_the_existing_pipeline_stores_it_as_a_new_lead_call_by_the_new_lead_agent(session):
    from app.worker.jobs.call_processing import _create_call_event

    seed(session)
    run(session, FakeGhl([log()]))
    payload = jobs(session, "process_call_event")[0].payload_json
    ev = _create_call_event(session, payload["call_id"], payload, payload["call_status"])
    assert (ev.call_id, ev.contact_id, ev.direction, ev.status) == ("L1", CORA_ID, "outbound", "completed")
    assert ev.campaign_name == "New Lead" and ev.voice_agent == "NewLead" and ev.model_id == AGENT
    assert ev.transcript == CONVERSATION and ev.duration_seconds == 42 and ev.call_started_at is not None
    assert ev.raw_payload_json["dialer"] == "shared_voice_agent"


# ── a reader job exists for every handed-off call ──────────────────────────────

class FakeWriteGhl:
    """Just enough GHL for hand_off_call to succeed."""
    FIELDS = [{"id": f"f-{k}", "name": f"call_{k}", "fieldKey": f"contact.call_{k}"}
              for k in ("purpose", "organization", "script", "facts")]

    def __init__(self):
        self.custom: dict[str, str] = {}
        self.writes = 0

    def find_contact_exact(self, *, phone="", email=""):
        return {"id": GHL_ID}

    def get_contact(self, cid):
        return {"contact": {"id": GHL_ID, "phone": CORA_ID, "customFields": [{"id": k, "value": v} for k, v in self.custom.items()]}}

    def get_location_fields(self):
        return self.FIELDS

    def update_contact_fields(self, cid, updates, *, mode_flags=None):
        self.writes += 1
        self.custom.update(updates)
        return {}


LIVE = SimpleNamespace(shadow_mode_enabled=False, ghl_writes_enabled=True)


def request(job_id="job-9"):
    return HandoffRequest(job_id=job_id, purpose="p", organization="o", script="s", facts="f", contact_id=CORA_ID,
                          campaign_name="New Lead")


def test_handing_off_a_call_schedules_exactly_one_reader_three_minutes_later(session):
    res = hand_off_call(session, FakeWriteGhl(), LIVE, request(), now=T0)
    assert res.status == "handed_to_ghl"
    (job,) = jobs(session, ing.INGEST_JOB_TYPE)
    assert job.entity_id == "job-9" and job.payload_json == {"handoff_job_id": "job-9", "attempt": 0}
    run_at = job.run_at if job.run_at.tzinfo else job.run_at.replace(tzinfo=timezone.utc)
    assert run_at == T0 + timedelta(seconds=180)


def test_replaying_the_dial_job_never_adds_a_second_reader_but_restores_a_lost_one(session):
    ghl = FakeWriteGhl()
    hand_off_call(session, ghl, LIVE, request(), now=T0)
    assert hand_off_call(session, ghl, LIVE, request(), now=T0).status == "already_handed"
    assert len(jobs(session, ing.INGEST_JOB_TYPE)) == 1 and ghl.writes == 1
    for j in jobs(session, ing.INGEST_JOB_TYPE):
        session.delete(j)                                    # the reader job was lost
    session.commit()
    assert hand_off_call(session, ghl, LIVE, request(), now=T0).status == "already_handed"
    assert len(jobs(session, ing.INGEST_JOB_TYPE)) == 1 and ghl.writes == 1


def test_a_finished_reader_is_not_recreated(session):
    ghl = FakeWriteGhl()
    hand_off_call(session, ghl, LIVE, request(), now=T0)
    jobs(session, ing.INGEST_JOB_TYPE)[0].status = "completed"
    session.commit()
    hand_off_call(session, ghl, LIVE, request(), now=T0)
    assert len(jobs(session, ing.INGEST_JOB_TYPE)) == 1


def test_a_shadow_or_refused_handoff_creates_no_reader(session):
    hand_off_call(session, FakeWriteGhl(), SimpleNamespace(shadow_mode_enabled=True, ghl_writes_enabled=True), request())
    hand_off_call(session, FakeWriteGhl(), LIVE, HandoffRequest(job_id="j", purpose="", organization="o", script="", facts="f", contact_id=CORA_ID))
    assert jobs(session, ing.INGEST_JOB_TYPE) == []


# ── the worker job ─────────────────────────────────────────────────────────────

def run_job(session, outcome=None, *, attempt=0, claimed=True, raises=None, agent_id=AGENT):
    from app.worker.jobs import shared_voice_jobs as sj

    job = MagicMock(id="rj", payload_json={"handoff_job_id": "job-1", "attempt": attempt})
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=session)
    cm.__exit__ = MagicMock(return_value=False)
    m = SimpleNamespace()
    with patch.object(sj, "get_settings", return_value=SimpleNamespace(ghl_shared_voice_agent_id=agent_id)), \
         patch.object(sj, "get_worker_id", return_value="w"), \
         patch.object(sj, "get_sync_session", return_value=cm), \
         patch.object(sj, "claim_job", return_value=job if claimed else None), \
         patch.object(sj, "mark_running"), \
         patch.object(sj, "complete_job") as complete, \
         patch.object(sj, "create_exception") as exc, \
         patch("app.adapters.ghl.GHLClient"), \
         patch("app.services.shared_voice_ingest.ingest_handoff_result", side_effect=raises, return_value=outcome) as ingest:
        sj.ingest_shared_voice_call_job("rj")
    m.complete, m.exception, m.ingest = complete, exc, ingest
    return m


def test_the_job_does_nothing_when_it_cannot_claim(session):
    m = run_job(session, claimed=False)
    m.ingest.assert_not_called()
    m.complete.assert_not_called()


def test_waiting_reschedules_the_next_look_with_the_next_attempt_number(session):
    m = run_job(session, ing.IngestOutcome("waiting", delay_seconds=300), attempt=1)
    (nxt,) = jobs(session, ing.INGEST_JOB_TYPE)
    assert nxt.entity_id == "job-1" and nxt.payload_json == {"handoff_job_id": "job-1", "attempt": 2}
    m.complete.assert_called_once()
    m.exception.assert_not_called()
    assert m.ingest.call_args.kwargs["agent_id"] == AGENT and m.ingest.call_args.kwargs["attempt"] == 1


@pytest.mark.parametrize("status", ["ingested", "already", "not_handed", "missing_handoff"])
def test_finished_outcomes_do_not_reschedule(session, status):
    m = run_job(session, ing.IngestOutcome(status))
    assert jobs(session, ing.INGEST_JOB_TYPE) == []
    m.complete.assert_called_once()
    m.exception.assert_not_called()


def test_giving_up_raises_one_warning_and_does_not_reschedule(session):
    m = run_job(session, ing.IngestOutcome("gave_up", reasons=["no_call_result_36h"]))
    assert jobs(session, ing.INGEST_JOB_TYPE) == []
    assert m.exception.call_count == 1 and m.exception.call_args.kwargs["type"] == "shared_voice_no_result"
    assert m.exception.call_args.kwargs["severity"] == "warning"


@pytest.mark.parametrize("attempt,alerts", [(0, 0), (2, 0), (3, 1), (4, 0), (12, 1)])
def test_a_crash_never_ends_the_chain_and_alerts_only_on_repeats(session, attempt, alerts):
    m = run_job(session, attempt=attempt, raises=KeyError("boom"))
    (nxt,) = jobs(session, ing.INGEST_JOB_TYPE)
    assert nxt.payload_json["attempt"] == attempt + 1
    m.complete.assert_called_once()
    assert m.exception.call_count == alerts
    if alerts:
        assert m.exception.call_args.kwargs["type"] == "shared_voice_ingest_failed"


def test_the_job_works_without_an_agent_id_setting_and_warns(session):
    m = run_job(session, ing.IngestOutcome("ingested"), agent_id=None)
    assert m.ingest.call_args.kwargs["agent_id"] == ""


def test_the_job_is_registered_and_routed_to_a_queue():
    from app.worker.jobs.shared_voice_jobs import ingest_shared_voice_call_job
    from app.worker.main import _JOB_QUEUE_ATTRS, get_job_registry

    assert get_job_registry()["ingest_shared_voice_call"] is ingest_shared_voice_call_job
    assert _JOB_QUEUE_ATTRS["ingest_shared_voice_call"] == "rq_default_queue"


def test_the_ghl_client_filters_call_logs_by_contact_only_when_asked():
    import httpx

    from app.adapters.ghl import GHLClient
    from app.config.settings import Settings

    s = Settings(_env_file=None, ghl_api_key="k", ghl_location_id="loc-1", ghl_retry_max=0, ghl_timeout_seconds=5)
    http = MagicMock(spec=httpx.Client)
    resp = MagicMock(spec=httpx.Response, status_code=200, content=b"x")
    resp.json.return_value = {"callLogs": [{"id": "a"}]}
    http.request.return_value = resp
    client = GHLClient(settings=s, _http=http)
    assert client.list_voice_call_logs(contact_id=GHL_ID, page_size=20) == [{"id": "a"}]
    assert http.request.call_args.kwargs["params"] == {"locationId": "loc-1", "page": 1, "pageSize": 20, "contactId": GHL_ID}
    client.list_voice_call_logs()
    assert "contactId" not in http.request.call_args.kwargs["params"]


# ── calls that never connected: read from the GHL conversation (Kes, 2026-12-04) ──────────────────────────────────

def call_msg(mid="M1", when=T0 + timedelta(minutes=2), status="busy", direction="outbound", kind="TYPE_CALL",
             duration=0, message_status=None):
    msg = {"id": mid, "messageType": kind, "direction": direction,
           "dateAdded": when.isoformat().replace("+00:00", "Z"), "meta": {"call": {"status": status, "duration": duration}}}
    if message_status is not None:
        msg["status"] = message_status
    return msg


class FakeConversations:
    def __init__(self, messages=None, error=None):
        self.messages, self.error = list(messages or []), error

    def get_conversations_by_contact(self, contact_id, limit=20):
        if self.error:
            raise self.error
        return [{"id": "C1"}]

    def get_conversation_messages(self, conversation_id, limit=20):
        return self.messages


LATER = T0 + timedelta(minutes=20)


@pytest.mark.parametrize("status,expected", [("busy", "busy"), ("no-answer", "no-answer"), ("failed", "failed"),
                                             ("canceled", "cancelled")])
def test_an_unanswered_call_in_the_conversation_is_found(status, expected):
    found = svr.find_unanswered_call([call_msg(status=status)], since=T0, now=LATER)
    assert found["id"] == "M1"
    p = svr.build_unanswered_payload(found, cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R",
                                     campaign_name="Cold Lead", phone=CORA_ID)
    assert p["call_id"] == "ghlmsg-M1" and p["call_status"] == expected and p["duration"] == 0
    assert p["campaign_name"] == "Cold Lead" and p["Agent"] == svr.COLD_AGENT_LABEL and p["phone_number_to"] == CORA_ID


def test_unanswered_statuses_are_recorded_with_no_follow_up_exactly_like_synthflow():
    from app.worker.jobs.call_processing import _FAILED_STATUSES, normalize_synthflow_outcome

    for status in ("busy", "no-answer", "failed", "canceled"):
        p = svr.build_unanswered_payload(call_msg(status=status), cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R")
        assert normalize_synthflow_outcome(p) in _FAILED_STATUSES


def test_a_call_record_younger_than_ten_minutes_is_not_trusted_yet():
    assert svr.find_unanswered_call([call_msg()], since=T0, now=T0 + timedelta(minutes=5)) is None


def test_a_first_call_that_connected_is_left_to_the_voice_ai_log():
    msgs = [call_msg("A", status="completed", duration=40), call_msg("B", when=T0 + timedelta(minutes=30), status="busy")]
    assert svr.find_unanswered_call(msgs, since=T0, now=T0 + timedelta(hours=2)) is None


def test_old_inbound_texts_and_taken_records_are_ignored():
    msgs = [call_msg("old", when=T0 - timedelta(hours=1)), call_msg("in", direction="inbound"),
            call_msg("sms", kind="TYPE_SMS"), call_msg("taken"), call_msg("M2", when=T0 + timedelta(minutes=3))]
    found = svr.find_unanswered_call(msgs, since=T0, now=LATER, taken_ids={"ghlmsg-taken"})
    assert found["id"] == "M2"


def test_no_call_log_but_an_unanswered_call_is_recorded_once(session):
    seed(session)
    out = ing.ingest_handoff_result(session, FakeGhl([]), "job-1", now=LATER, agent_id=AGENT,
                                    conversations_client=FakeConversations([call_msg()]))
    assert out.status == "ingested" and out.call_id == "ghlmsg-M1"
    assert row(session).ghl_call_id == "ghlmsg-M1" and row(session).error is None
    (job,) = jobs(session, "process_call_event")
    assert job.payload_json["call_status"] == "busy" and job.payload_json["contact_id"] == CORA_ID
    again = ing.ingest_handoff_result(session, FakeGhl([]), "job-1", now=LATER, agent_id=AGENT,
                                      conversations_client=FakeConversations([call_msg()]))
    assert again.status == "already" and len(jobs(session, "process_call_event")) == 1


def test_a_voice_ai_log_wins_over_the_conversation(session):
    seed(session)
    out = ing.ingest_handoff_result(session, FakeGhl([log()]), "job-1", now=LATER, agent_id=AGENT,
                                    conversations_client=FakeConversations([call_msg()]))
    assert out.call_id == "L1"


@pytest.mark.parametrize("conv", [None, FakeConversations(error=GHLError("no", status_code=401)), FakeConversations([])])
def test_without_a_readable_unanswered_call_the_reader_keeps_waiting(session, conv):
    seed(session)
    out = ing.ingest_handoff_result(session, FakeGhl([]), "job-1", now=LATER, agent_id=AGENT, conversations_client=conv)
    assert out.status == "waiting" and out.reasons == ["no_call_log_yet"] and jobs(session, "process_call_event") == []


def test_the_job_reads_the_conversation_with_the_conversations_token(session):
    from app.worker.jobs import shared_voice_jobs as sj

    job = MagicMock(id="rj", payload_json={"handoff_job_id": "job-1", "attempt": 0})
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=session)
    cm.__exit__ = MagicMock(return_value=False)
    settings = SimpleNamespace(ghl_shared_voice_agent_id=AGENT, ghl_conversations_api_key="conv-token")
    with patch.object(sj, "get_settings", return_value=settings), patch.object(sj, "get_worker_id", return_value="w"), \
         patch.object(sj, "get_sync_session", return_value=cm), patch.object(sj, "claim_job", return_value=job), \
         patch.object(sj, "mark_running"), patch.object(sj, "complete_job"), patch.object(sj, "create_exception"), \
         patch("app.adapters.ghl.GHLClient") as client_cls, \
         patch("app.services.shared_voice_ingest.ingest_handoff_result", return_value=ing.IngestOutcome("ingested")) as ingest:
        sj.ingest_shared_voice_call_job("rj")
    assert [c.kwargs.get("api_key_override") for c in client_cls.call_args_list] == [None, "conv-token"]
    assert ingest.call_args.kwargs["conversations_client"] is not None


# ── stuck "ringing" and calls dropped at pickup (Kes, 2026-12-06; live cases 2026-12-05) ────────────────────────────

def test_a_call_stuck_on_ringing_uses_the_message_result():
    msg = call_msg(status="ringing", message_status="failed")
    found = svr.find_unanswered_call([msg], since=T0, now=LATER)
    assert found["id"] == "M1"
    p = svr.build_unanswered_payload(found, cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R")
    assert p["call_status"] == "failed" and p["end_call_reason"] == ""


def test_a_call_still_ringing_with_no_result_is_left_alone():
    assert svr.find_unanswered_call([call_msg(status="ringing")], since=T0, now=T0 + timedelta(hours=3)) is None


@pytest.mark.parametrize("secs", [0, 1, 3, 4, 5])
def test_a_completed_call_of_five_seconds_or_less_is_recorded_as_dropped(secs):
    found = svr.find_unanswered_call([call_msg(status="completed", duration=secs)], since=T0, now=T0 + timedelta(hours=2))
    assert found["id"] == "M1"
    p = svr.build_unanswered_payload(found, cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R")
    assert p["call_status"] == "no-answer" and p["end_call_reason"] == svr.DROPPED_REASON


def test_a_dropped_call_waits_an_hour_for_a_late_voice_ai_log():
    msg = call_msg(status="completed", duration=1)
    assert svr.find_unanswered_call([msg], since=T0, now=T0 + timedelta(minutes=50)) is None
    assert svr.find_unanswered_call([msg], since=T0, now=T0 + timedelta(minutes=63)) is not None


@pytest.mark.parametrize("secs", [6, 7, 45, None])
def test_a_longer_or_unknown_completed_call_is_left_to_the_voice_ai_log(secs):
    assert svr.find_unanswered_call([call_msg(status="completed", duration=secs)], since=T0,
                                    now=T0 + timedelta(hours=3)) is None


def test_regression_four_second_pickup_drop_of_2026_12_09_is_recorded_not_warned():
    """Live case: GHL dialed 3 minutes after the handoff, 'completed', 4 seconds, no Voice AI log. Before the limit was 5
    it waited 36 hours and raised shared_voice_no_result."""
    msg = call_msg(status="completed", duration=4)
    assert svr.find_unanswered_call([msg], since=T0, now=T0 + timedelta(minutes=50)) is None   # still waits the hour
    found = svr.find_unanswered_call([msg], since=T0, now=T0 + timedelta(minutes=63))
    p = svr.build_unanswered_payload(found, cora_contact_id=CORA_ID, ghl_contact_id=GHL_ID, reference="R")
    assert p["call_status"] == "no-answer" and p["end_call_reason"] == svr.DROPPED_REASON


def test_the_shortest_call_that_reached_the_agent_is_never_called_dropped():
    assert svr.DROPPED_MAX_SECONDS < 6


def test_a_dropped_call_is_recorded_with_no_follow_up():
    from app.worker.jobs.call_processing import _FAILED_STATUSES, normalize_synthflow_outcome

    p = svr.build_unanswered_payload(call_msg(status="completed", duration=1), cora_contact_id=CORA_ID,
                                     ghl_contact_id=GHL_ID, reference="R")
    assert normalize_synthflow_outcome(p) in _FAILED_STATUSES
