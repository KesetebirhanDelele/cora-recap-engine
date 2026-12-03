"""Spec/57 C7: bookings and transfers on GHL shared voice agent calls, and the follow-up they need.

The action and appointment shapes are those read from real calls on 2026-12-03. No network, no real GHL, no calls.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLError
from app.core import callback_followup as cf
from app.core import shared_voice_actions as sva
from app.core import shared_voice_result as svr
from app.core.intent_actions import handle_intent
from app.core.intent_detection import _extract_executed_actions
from app.models.base import Base
from app.models.call_event import CallEvent
from app.models.lead_state import LeadState
from app.models.scheduled_job import ScheduledJob
from app.models.shared_voice_handoff import SharedVoiceHandoff
from app.services import shared_voice_ingest as ing

DIRECTORY = cf.parse_directory(None)
ROSE, BALA_K = DIRECTORY[0], DIRECTORY[2]
STARTED = datetime(2026, 12, 3, 17, 59, 48, tzinfo=timezone.utc)        # 11:59:48 AM Central
PHONE, GHL_ID, AGENT = "+15550007777", "nggGZQByw53cbL8ws9Xg", "6b039903795bad597568a7ca"
TRANSCRIPT = ('bot:Hi Kes. You can say "stop calling" at any time.\nhuman:Yes, I would like support please.\n'
              "human:I was actually hoping to speak with Rose right now.\nbot:Let me transfer you.")

BOOKING_ACTION = {"actionType": "APPOINTMENT_BOOKING", "actionName": "Appointment Booking Action",
                  "executedAt": "2026-12-03T18:02:15.504Z"}
TRANSFER_ACTION = {"actionType": "CALL_TRANSFER", "actionName": "admissions_transfer_roselen",
                   "executedAt": "2026-12-03T18:02:39.540Z"}


def appointment(**kw):
    base = {"id": "appt-1", "calendarId": BALA_K["calendar_id"], "startTime": "2026-12-04 04:30:00",
            "dateAdded": "2026-12-03 12:02:15", "appointmentStatus": "confirmed", "deleted": False}
    base.update(kw)
    return base


def outcome(booking="none", transfers=(), appointments=()):
    return {"booking": booking, "transfers": list(transfers), "appointments": list(appointments)}


def words(intent):
    return {"intent": intent, "confidence": 0.9, "entities": {"datetime": None, "channel": None}}


# ── reading GHL's actions ──────────────────────────────────────────────────────

def test_actions_are_read_in_the_order_they_ran():
    second = {"actionType": "CALL_TRANSFER", "actionName": "taiwo_ipbc_payment", "executedAt": "2026-12-03T18:05:00Z"}
    assert sva.parse_actions([second, TRANSFER_ACTION, BOOKING_ACTION]) == (
        True, ["admissions_transfer_roselen", "taiwo_ipbc_payment"])


@pytest.mark.parametrize("raw", [None, [], {}, "x", [None, 1, "a"], [{"actionType": "SMS"}]])
def test_unreadable_or_other_actions_mean_nothing_happened(raw):
    assert sva.parse_actions(raw) == (False, [])


def test_the_real_appointment_is_matched_to_the_call():
    (found,) = sva.match_appointments([appointment()], call_started=STARTED, duration_seconds=162)
    assert found["appointment_id"] == "appt-1" and found["calendar_id"] == BALA_K["calendar_id"]
    assert found["start"].startswith("2026-12-04T04:30:00-06:00")        # no offset in GHL: read as Central


@pytest.mark.parametrize("event", [
    appointment(dateAdded="2026-07-15 19:35:14"),                 # an old appointment
    appointment(dateAdded="2026-12-03 11:50:00"),                 # made before the call
    appointment(dateAdded="2026-12-03 13:30:00"),                 # made long after the call
    appointment(appointmentStatus="cancelled"),
    appointment(appointmentStatus=None, appoinmentStatus="cancelled"),
    appointment(deleted=True),
    appointment(dateAdded="garbage"),
    "not a dict",
])
def test_other_appointments_do_not_confirm_the_booking(event):
    assert sva.match_appointments([event], call_started=STARTED, duration_seconds=162) == []


def test_booking_outcomes():
    assert sva.build_outcome(False, [], [])["booking"] == "none"
    assert sva.build_outcome(True, [{"appointment_id": "a"}], [])["booking"] == "confirmed"
    assert sva.build_outcome(True, [], [])["booking"] == "not_found"
    assert sva.build_outcome(True, None, [])["booking"] == "unverified"


def test_a_record_read_before_c7_is_rebuilt_and_its_booking_is_unverified():
    old = {"ghl_executed_call_actions": [BOOKING_ACTION, TRANSFER_ACTION]}
    assert sva.outcome_of(old) == outcome("unverified", ["admissions_transfer_roselen"])
    assert sva.outcome_of(None) == outcome()


def test_only_a_confirmed_booking_counts_in_the_reports():
    entry = sva.booked_executed_actions(outcome("confirmed"))
    assert _extract_executed_actions(entry)["booking_success"] and "action_ghl_create_booking" in str(entry)
    for state in ("none", "not_found", "unverified"):
        assert sva.booked_executed_actions(outcome(state)) is None


# ── intent ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("said", ["do_not_call", "wrong_number"])
def test_a_stop_request_outranks_a_booking_and_a_transfer(said):
    got = sva.resolve_intent(words(said), outcome("confirmed", ["admissions_transfer_roselen"]))
    assert got["intent"] == said


@pytest.mark.parametrize("said,found,intent,flags", [
    ("not_interested", outcome("confirmed"), "booked", {"booked": True}),          # "no thanks" after booking
    ("callback_request", outcome("confirmed", ["x"]), "booked", {"booked": True}),
    ("partial_engagement", outcome("none", ["x"]), "human_transfer_request", {"transfer_attempted": True}),
    (None, outcome("not_found"), "failed_booking", {"no_ai_redial": True}),
    ("callback_request", outcome("unverified"), "failed_booking", {"no_ai_redial": True}),
    ("human_transfer_request", outcome(), "human_transfer_request", {"transfer_failed": True}),
    ("failed_booking", outcome(), "failed_booking", {"no_ai_redial": True}),
])
def test_resolved_intent(said, found, intent, flags):
    got = sva.resolve_intent(words(said) if said else None, found)
    assert got["intent"] == intent
    for key, value in flags.items():
        assert got["entities"][key] == value


@pytest.mark.parametrize("said", ["callback_with_time", "not_interested", "partial_engagement", None])
def test_without_actions_the_leads_words_stand(said):
    original = words(said) if said else None
    assert sva.resolve_intent(original, outcome()) == original


@pytest.mark.parametrize("intent,found,reason", [
    ("human_transfer_request", outcome("none", ["x"]), "transfer_attempted"),
    ("booked", outcome("confirmed", ["x"]), "transfer_attempted"),       # the real call: booked AND transferred
    ("booked", outcome("confirmed"), None),
    ("failed_booking", outcome("not_found"), "booking_unconfirmed"),
    ("failed_booking", outcome("unverified"), "booking_unconfirmed"),
    ("failed_booking", outcome(), "booking_unconfirmed"),
    ("human_transfer_request", outcome(), "asked_not_connected"),
    ("partial_engagement", outcome(), None),
    ("do_not_call", outcome("none", ["x"]), None),
    ("wrong_number", outcome("not_found"), None),
])
def test_when_a_person_must_follow_up(intent, found, reason):
    assert sva.followup_reason(intent, found) == reason


# ── staff and wording ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("action,key", [
    ("admissions_transfer_roselen", "roselen"), ("taiwo_ipbc_payment", "taiwo"), ("customer_support_farhat", "farhat"),
    ("customer_support_balamurali", "balamurali"), ("customer_support_bala", "balakrishna"),
])
def test_every_transfer_action_names_its_staff_member(action, key):
    assert sva.transfer_staff(action, DIRECTORY)["key"] == key


def test_transfer_task_wording_never_claims_the_transfer_connected_or_failed():
    appt = sva.match_appointments([appointment()], call_started=STARTED, duration_seconds=162)
    task = sva.build_task("transfer_attempted", outcome("confirmed", ["admissions_transfer_roselen"], appt),
                          lead_name="Sam Lee", phone=PHONE, started=STARTED, directory=DIRECTORY)
    assert task["title"] == "CHECK TRANSFER: call Sam Lee back if you did not speak with them"
    d = task["description"]
    assert "Roselen Flores" in d and "does not tell Cora whether the transfer was answered" in d
    assert "Thursday Dec 3 at 11:59 AM Central" in d
    assert "Friday Dec 4 at 4:30 AM Central on Balakrishna K's calendar" in d
    assert "failed" not in d.lower()


def test_other_task_wordings():
    booking = sva.build_task("booking_unconfirmed", outcome("not_found"), lead_name="", phone="", started=None,
                             directory=DIRECTORY)
    assert booking["title"].startswith("CALL BACK NOW: booking for the lead")
    assert "no appointment was found" in booking["description"] and "phone not on file" in booking["description"]
    asked = sva.build_task("asked_not_connected", outcome(), lead_name="Sam", phone=PHONE, started=STARTED,
                           directory=DIRECTORY)
    assert "no transfer was tried" in asked["description"] and "No appointment was booked" in asked["description"]


# ── the call record ────────────────────────────────────────────────────────────

def ghl_log(actions, transcript=TRANSCRIPT, duration=162):
    return {"id": "L1", "createdAt": "2026-12-03T17:59:48.581Z", "agentId": AGENT, "transcript": transcript,
            "duration": duration, "summary": "s", "executedCallActions": actions}


def test_a_call_that_ran_an_action_is_never_filed_as_voicemail_or_no_answer():
    p = svr.build_call_payload(ghl_log([TRANSFER_ACTION], transcript="", duration=2), cora_contact_id=PHONE,
                               ghl_contact_id=GHL_ID, reference="R")
    assert p["status"] == "completed" and p["end_call_reason"] == ""


class FakeGhl:
    def __init__(self, logs, appointments=(), error=None, name_error=False):
        self.logs, self.appointments, self.error, self.name_error = logs, list(appointments), error, name_error
        self.appointment_reads = 0

    def list_voice_call_logs(self, page=1, page_size=25, contact_id=None):
        return self.logs

    def list_contact_appointments(self, contact_id):
        self.appointment_reads += 1
        if self.error:
            raise self.error
        return self.appointments

    def get_contact(self, contact_id):
        if self.name_error:
            raise GHLError("x", status_code=500)
        return {"contact": {"firstName": "sam", "lastName": "lee"}}


@pytest.fixture
def session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


def seed_handoff(session):
    now = datetime.now(timezone.utc)
    session.add(ScheduledJob(id="job-1", job_type="launch_outbound_call", entity_type="lead", entity_id=PHONE, run_at=now,
                             status="completed", version=0, created_at=now, updated_at=now,
                             payload_json={"contact_id": PHONE, "phone_number": PHONE, "campaign_name": "New Lead"}))
    session.add(SharedVoiceHandoff(id=str(uuid.uuid4()), job_id="job-1", reference="SVC-1", contact_id=GHL_ID,
                                   campaign_name="New Lead", status="handed_to_ghl",
                                   written_at=STARTED - timedelta(minutes=1)))
    session.commit()


def ingest(session, ghl, minutes=5, attempt=0):
    return ing.ingest_handoff_result(session, ghl, "job-1", now=STARTED + timedelta(minutes=minutes), attempt=attempt,
                                     agent_id=AGENT)


def processed(session):
    (job,) = session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "process_call_event")).all()
    return job.payload_json


def test_ingest_stores_a_confirmed_booking_the_name_and_the_phone(session):
    seed_handoff(session)
    assert ingest(session, FakeGhl([ghl_log([BOOKING_ACTION, TRANSFER_ACTION])], [appointment()])).status == "ingested"
    p = processed(session)
    assert p["ghl_outcome"]["booking"] == "confirmed" and p["ghl_outcome"]["transfers"] == ["admissions_transfer_roselen"]
    assert _extract_executed_actions(p["executed_actions"])["booking_success"]
    assert p["lead_name"] == "Sam Lee" and p["phone_number_to"] == PHONE


def test_ingest_without_a_booking_action_does_not_read_appointments(session):
    seed_handoff(session)
    ghl = FakeGhl([ghl_log([TRANSFER_ACTION])], name_error=True)
    assert ingest(session, ghl).status == "ingested" and ghl.appointment_reads == 0
    p = processed(session)
    assert p["ghl_outcome"]["booking"] == "none" and "executed_actions" not in p and p["lead_name"] == ""


def test_a_booking_with_no_appointment_is_not_found(session):
    seed_handoff(session)
    ingest(session, FakeGhl([ghl_log([BOOKING_ACTION])], []))
    assert processed(session)["ghl_outcome"]["booking"] == "not_found"


def test_unreadable_appointments_wait_then_ask_staff_to_check(session):
    seed_handoff(session)
    ghl = FakeGhl([ghl_log([BOOKING_ACTION])], error=GHLError("boom", status_code=502))
    soon = ingest(session, ghl, minutes=5)
    assert soon.status == "waiting" and soon.reasons == ["appointments_GHLError:502"]
    assert session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "process_call_event")).all() == []
    assert session.scalars(select(SharedVoiceHandoff)).one().ghl_call_id is None
    assert ingest(session, ghl, minutes=45, attempt=4).status == "ingested"
    assert processed(session)["ghl_outcome"]["booking"] == "unverified"


# ── what Cora schedules ────────────────────────────────────────────────────────

def seed_lead(session):
    now = datetime.now(tz=timezone.utc)
    session.add(LeadState(id=str(uuid.uuid4()), contact_id=PHONE, normalized_phone=PHONE, campaign_name="New Lead",
                          status="active", version=0, created_at=now, updated_at=now))
    session.add(ScheduledJob(id="redial", job_type="launch_outbound_call", entity_type="lead", entity_id=PHONE, run_at=now,
                             status="pending", payload_json={"contact_id": PHONE}, version=0, created_at=now, updated_at=now))
    session.commit()


@pytest.mark.parametrize("said,found", [
    ("human_transfer_request", outcome()),
    ("partial_engagement", outcome("none", ["admissions_transfer_roselen"])),
    ("callback_request", outcome("confirmed")),
    ("failed_booking", outcome()),
    (None, outcome("not_found")),
])
def test_no_ai_redial_after_a_booking_a_transfer_or_a_request_that_went_nowhere(session, said, found):
    seed_lead(session)
    result = sva.resolve_intent(words(said) if said else None, found)
    handle_intent(session=session, intent_result=result, contact_id=PHONE, phone=PHONE, current_job_id="other",
                  settings=MagicMock())
    session.expire_all()
    live = session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "launch_outbound_call",
                                                      ScheduledJob.status == "pending")).all()
    assert live == []


def call_event(session, payload, intent=None):
    now = datetime.now(tz=timezone.utc)
    event = CallEvent(id=str(uuid.uuid4()), call_id=str(uuid.uuid4()), contact_id=PHONE, status="completed",
                      direction="outbound", transcript=TRANSCRIPT, duration_seconds=162, raw_payload_json=payload,
                      lead_name="Sam Lee", detected_intent=intent, start_time_utc=STARTED, campaign_name="New Lead",
                      dedupe_key=str(uuid.uuid4()), created_at=now)
    session.add(event)
    session.flush()
    return event


def analysis(create_task=False, description="", assign_to=""):
    from app.core.ai_message_generator import GhlCallAnalysisResult

    return GhlCallAnalysisResult(
        task_title="AI title" if create_task else "", task_description=description, assign_to=assign_to,
        is_lead_classification=True, lead_classification="warm_lead", create_task=create_task, outbound_call_details="",
        call_detailed_summary="", ai_campaign="Yes", call_start_time_formatted="", task_due_date="")


def shared_task(session, event, given):
    from app.worker.jobs.crm_jobs import _shared_voice_task

    with patch("app.core.app_config.get_config_value", return_value=None), \
         patch("app.core.ai_message_generator._load_admissions_ghl_id", return_value="ADMISSIONS"):
        return _shared_voice_task(session, MagicMock(), event, given, PHONE)


def test_a_transfer_gets_one_task_for_the_person_rung_even_when_the_ai_wrote_its_own(session):
    event = call_event(session, {"dialer": "shared_voice_agent",
                                 "ghl_outcome": outcome("confirmed", ["admissions_transfer_roselen"])}, "booked")
    got = shared_task(session, event, analysis(True, "Send pricing.", "SOMEONE_ELSE"))
    assert got.create_task and got.assign_to == ROSE["ghl_id"] and got.task_title.startswith("CHECK TRANSFER: call Sam Lee")
    assert "Send pricing." in got.task_description


def test_asked_for_a_person_with_no_transfer_forces_a_task(session):
    event = call_event(session, {"dialer": "shared_voice_agent", "ghl_outcome": outcome()}, "human_transfer_request")
    got = shared_task(session, event, analysis(False))
    assert got.create_task and got.assign_to == "ADMISSIONS" and got.task_title.startswith("CALL BACK NOW")


def test_a_clean_booking_leaves_the_ai_analysis_alone(session):
    event = call_event(session, {"dialer": "shared_voice_agent", "ghl_outcome": outcome("confirmed")}, "booked")
    given = analysis(False)
    assert shared_task(session, event, given) is given


@pytest.mark.parametrize("found,intent,runs", [
    (outcome(), "human_transfer_request", True),
    (outcome("none", ["admissions_transfer_roselen"]), "human_transfer_request", False),
    (outcome("confirmed"), "booked", False),
    (outcome("not_found"), "failed_booking", False),
])
def test_the_email_follow_up_runs_only_when_nobody_was_rung(session, found, intent, runs):
    from app.services import callback_followup as service

    event = call_event(session, {"dialer": "shared_voice_agent", "ghl_outcome": found}, intent)
    with patch.object(service, "follow_up", return_value="row") as follow, patch.object(service, "_cfg", return_value=None):
        service.process_call(session, MagicMock(), event, analysis(False), contact_id=PHONE, contact_phone=PHONE)
    assert follow.called is runs
    if runs:
        assert "no transfer was tried" in follow.call_args.kwargs["what_happened"]


# ── through the analysis job ───────────────────────────────────────────────────

@pytest.mark.parametrize("found,transcript,intent", [
    (outcome("confirmed", ["admissions_transfer_roselen"]), TRANSCRIPT, "booked"),
    (outcome("none", ["admissions_transfer_roselen"]), TRANSCRIPT, "human_transfer_request"),
    (outcome("confirmed"), TRANSCRIPT + "\nhuman:Please stop calling me.", "do_not_call"),
])
def test_the_analysis_job_applies_the_call_outcome(session, found, transcript, intent):
    from tests.unit.test_shared_agent_optout import handled, run_analysis

    payload = {"dialer": "shared_voice_agent", "ghl_outcome": found}
    booked = sva.booked_executed_actions(found)
    if booked:
        payload["executed_actions"] = booked
    handle, _, event = run_analysis(session, payload, transcript)
    assert handled(handle) == [intent] and event.detected_intent == intent
