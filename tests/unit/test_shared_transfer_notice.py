"""Spec/57 C7: the email to the staff member a shared voice agent call was transferred to, and its single reminder.

No network, no SMTP, no real GHL: a fake task list, a fake sender and an in-memory SQLite database.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.adapters.ghl import GHLError
from app.core import shared_transfer_notice as rules
from app.models.exception import ExceptionRecord
from app.models.scheduled_job import ScheduledJob
from app.services import shared_transfer_notice as notice
from tests.unit.test_shared_agent_outcomes import (
    DIRECTORY,
    PHONE,
    analysis,
    call_event,
    outcome,
    session,
)

__all__ = ["session"]

CT = ZoneInfo("America/Chicago")
ROSE, BALAMURALI = DIRECTORY[0], DIRECTORY[4]
ROSTER = [{"name": "Balamurali Kasula", "ghl_id": "x", "days": [0, 1, 2, 3, 4], "shift_start": "18:00",
           "shift_end": "02:00"}]
TITLE = "CHECK TRANSFER: call Sam Lee back if you did not speak with them"
SETTINGS = MagicMock()


def central(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=CT)          # 3 Dec 2026 is a Thursday


@pytest.fixture(autouse=True)
def no_config():
    values = {"staff_directory": None, "support_staff_roster": None}
    with patch.object(notice, "_config", side_effect=lambda s, st, key: values.get(key)):
        yield values


# ── rules ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sent,due", [
    (central(3, 10, 0), central(3, 11, 0)),        # inside office hours
    (central(3, 16, 30), central(4, 9, 30)),       # half an hour today, half tomorrow
    (central(3, 20, 0), central(4, 10, 0)),        # evening
    (central(4, 16, 45), central(7, 9, 45)),       # Friday over the weekend
])
def test_one_office_hour_for_admissions(sent, due):
    assert rules.reminder_due(sent, rules.shifts_for(ROSE, ROSTER)) == due


def test_support_people_are_timed_against_their_own_overnight_shift():
    shifts = rules.shifts_for(BALAMURALI, ROSTER)
    assert rules.reminder_due(central(3, 19, 0), shifts) == central(3, 20, 0)
    assert rules.reminder_due(central(3, 12, 0), shifts) == central(3, 19, 0)
    assert rules.reminder_due(central(4, 1, 30), shifts) == central(4, 18, 30)


def test_a_support_person_missing_from_the_roster_works_office_hours():
    assert rules.reminder_due(central(3, 10), rules.shifts_for(BALAMURALI, [])) == central(3, 11)


def test_find_task_by_id_or_exact_title():
    tasks = [{"id": "a", "title": TITLE, "completed": True}, {"id": "b", "title": TITLE, "completed": False}]
    assert rules.find_task(tasks, task_id="a", title=TITLE)["completed"] is True
    assert rules.find_task(tasks, task_id="", title=TITLE)["id"] == "b"
    assert rules.find_task(tasks, task_id="zz", title=TITLE) is None
    assert rules.find_task([], task_id="", title=TITLE) is None


def test_email_wording():
    subject, body = rules.build_email(reminder=False, person_name="Roselen Flores", lead_name="Sam Lee", phone=PHONE,
                                      task_title=TITLE, called_at=central(3, 11, 59), booking_line="")
    assert subject == "Did you get the transfer from Sam Lee?"
    assert body.startswith("Hi Roselen,") and "Thursday Dec 3 at 11:59 AM Central" in body and PHONE in body
    assert "mark the task complete" in body and TITLE in body
    again, body2 = rules.build_email(reminder=True, person_name="Roselen Flores", lead_name="", phone="",
                                     task_title=TITLE, called_at=None, booking_line="")
    assert again == "Reminder: the transfer from a lead is still open" and "still open" in body2


# ── stages ─────────────────────────────────────────────────────────────────────

class Mail:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def __call__(self, to, subject, body):
        if self.error:
            raise self.error
        self.sent.append((to, subject, body))


class Tasks:
    def __init__(self, tasks=(), error=None):
        self.tasks, self.error = list(tasks), error

    def list_contact_tasks(self, contact_id):
        if self.error:
            raise self.error
        return self.tasks


def transfer_event(session, found=None, intent="human_transfer_request"):
    found = found or outcome("none", ["admissions_transfer_roselen"])
    return call_event(session, {"dialer": "shared_voice_agent", "ghl_outcome": found}, intent)


def queued(session):
    return session.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "shared_transfer_notice")
                           .order_by(ScheduledJob.run_at)).all()


def schedule(session, event):
    return notice.schedule_first_notice(session, SETTINGS, event, ghl_contact_id="ghl-1", task_id="t1",
                                        task_title=TITLE, phone=PHONE, now=central(3, 12))


def payload(event, **kw):
    base = {"call_event_id": event.id, "stage": "first", "attempt": 0, "staff_key": "roselen",
            "ghl_contact_id": "ghl-1", "task_id": "t1", "task_title": TITLE, "phone": PHONE}
    base.update(kw)
    return base


def run(session, data, *, mail=None, ghl=None, now=central(3, 12)):
    return notice.run_notice(session, SETTINGS, data, ghl=ghl or Tasks(), now=now, send=mail or Mail())


def test_the_person_rung_is_queued_once(session):
    event = transfer_event(session)
    assert schedule(session, event) is True and schedule(session, event) is False
    (job,) = queued(session)
    assert job.payload_json["staff_key"] == "roselen" and job.payload_json["stage"] == "first"


@pytest.mark.parametrize("found,intent", [
    (outcome("confirmed"), "booked"),
    (outcome(), "human_transfer_request"),
    (outcome("none", ["admissions_transfer_roselen"]), "do_not_call"),
    (outcome("none", ["transfer_to_somebody_unknown"]), "human_transfer_request"),
])
def test_nobody_is_emailed_without_a_transfer_to_a_known_person(session, found, intent):
    assert schedule(session, transfer_event(session, found, intent)) is False and queued(session) == []


def test_the_first_email_goes_to_the_staff_member_and_schedules_one_reminder(session):
    event = transfer_event(session)
    mail = Mail()
    assert run(session, payload(event), mail=mail).status == "sent"
    ((to, subject, _),) = mail.sent
    assert to == [ROSE["email"]] and subject.startswith("Did you get the transfer")
    (job,) = queued(session)
    assert job.payload_json["stage"] == "reminder"
    assert job.run_at.replace(tzinfo=job.run_at.tzinfo or timezone.utc) == central(3, 13).astimezone(timezone.utc)


def test_an_open_task_gets_one_reminder_and_nothing_after_it(session):
    event = transfer_event(session)
    mail = Mail()
    got = run(session, payload(event, stage="reminder"), mail=mail, ghl=Tasks([{"id": "t1", "completed": False}]))
    assert got.status == "sent" and mail.sent[0][1].startswith("Reminder:") and queued(session) == []


@pytest.mark.parametrize("tasks,status", [([{"id": "t1", "completed": True}], "completed"), ([], "task_gone")])
def test_a_completed_or_removed_task_is_not_reminded(session, tasks, status):
    mail = Mail()
    got = run(session, payload(transfer_event(session), stage="reminder"), mail=mail, ghl=Tasks(tasks))
    assert got.status == status and mail.sent == [] and queued(session) == []


def test_an_unreadable_task_is_retried_then_reported_never_reminded(session):
    event = transfer_event(session)
    mail, ghl = Mail(), Tasks(error=GHLError("x", status_code=502))
    assert run(session, payload(event, stage="reminder"), mail=mail, ghl=ghl).status == "retry"
    assert run(session, payload(event, stage="reminder", attempt=5), mail=mail, ghl=ghl).status == "failed"
    assert mail.sent == [] and len(queued(session)) == 1


def test_a_failed_send_is_retried_then_reported_and_no_reminder_is_scheduled(session):
    event = transfer_event(session)
    mail = Mail(error=RuntimeError("smtp down"))
    assert run(session, payload(event), mail=mail).status == "retry"
    (job,) = queued(session)
    assert job.payload_json["stage"] == "first" and job.payload_json["attempt"] == 1
    assert run(session, payload(event, attempt=2), mail=mail).status == "failed" and len(queued(session)) == 1


def test_the_real_sender_raises_when_mail_cannot_go_out():
    with pytest.raises(RuntimeError):
        notice._smtp(MagicMock(smtp_enabled=False))(["a@example.com"], "s", "b")


# ── wiring ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("result,task_id", [({"task": {"id": "T9"}}, "T9"), ({"id": "T8"}, "T8"), ({}, "")])
def test_the_task_job_queues_the_email_with_the_task_id(session, result, task_id):
    from app.worker.jobs.crm_jobs import _queue_transfer_notice

    event = transfer_event(session)
    _queue_transfer_notice(session, SETTINGS, event, "ghl-1", result, analysis(True), PHONE)
    (job,) = queued(session)
    assert job.payload_json["task_id"] == task_id


def test_a_failure_to_queue_is_reported_and_does_not_fail_the_task_job(session):
    from app.worker.jobs.crm_jobs import _queue_transfer_notice

    event = transfer_event(session)
    with patch.object(notice, "schedule_first_notice", side_effect=RuntimeError("boom")):
        _queue_transfer_notice(session, SETTINGS, event, "ghl-1", {}, analysis(True), PHONE)
    (record,) = session.scalars(select(ExceptionRecord)).all()
    assert record.type == "shared_transfer_notice_failed"


def run_job(session, flags, outcome_status="sent"):
    from app.worker.jobs import shared_transfer_jobs as jobs

    now = datetime.now(timezone.utc)
    session.add(ScheduledJob(id="n1", job_type="shared_transfer_notice", entity_type="call", entity_id="c1",
                             run_at=now, status="pending", payload_json={"call_event_id": "c1"}, version=0,
                             created_at=now - timedelta(minutes=1), updated_at=now))
    session.commit()
    job = session.get(ScheduledJob, "n1")
    with patch.object(jobs, "claim_job", return_value=job), patch.object(jobs, "mark_running"), \
         patch.object(jobs, "complete_job") as done, patch.object(jobs, "release_job_to_pending") as released, \
         patch.object(jobs, "get_worker_id", return_value="w"), patch.object(jobs, "get_settings"), \
         patch.object(jobs, "get_sync_session") as ctx, patch("app.adapters.ghl.GHLClient"), \
         patch("app.core.mode_flags.get_mode_flags", return_value=flags), \
         patch.object(notice, "run_notice", return_value=notice.NoticeOutcome(outcome_status)) as ran:
        ctx.return_value.__enter__ = lambda _: session
        ctx.return_value.__exit__ = MagicMock(return_value=False)
        jobs.shared_transfer_notice_job("n1")
    return ran, done, released


@pytest.mark.parametrize("paused,shadow,writes", [(True, False, True), (False, True, True), (False, False, False)])
def test_nothing_is_sent_while_paused_shadowed_or_writes_off(session, paused, shadow, writes):
    flags = MagicMock(system_paused=paused, shadow_mode_enabled=shadow, ghl_writes_enabled=writes)
    ran, done, released = run_job(session, flags)
    assert not ran.called and not done.called and released.called


def test_the_job_completes_and_reports_a_final_failure(session):
    flags = MagicMock(system_paused=False, shadow_mode_enabled=False, ghl_writes_enabled=True)
    ran, done, _ = run_job(session, flags, "failed")
    assert ran.called and done.called
    assert [r.type for r in session.scalars(select(ExceptionRecord))] == ["shared_transfer_notice_failed"]


def test_the_job_is_registered():
    from app.worker.jobs.shared_transfer_jobs import shared_transfer_notice_job
    from app.worker.main import _JOB_QUEUE_ATTRS, get_job_registry

    assert get_job_registry()["shared_transfer_notice"] is shared_transfer_notice_job
    assert _JOB_QUEUE_ATTRS["shared_transfer_notice"] == "rq_callback_queue"


@pytest.mark.parametrize("task_result,emails", [({"task": {"id": "T9"}}, 1), ({"shadow": True}, 0)])
def test_the_real_task_job_creates_the_task_and_queues_the_email(session, task_result, emails):
    from app.worker.jobs import crm_jobs

    event = transfer_event(session)
    now = datetime.now(timezone.utc)
    session.add(ScheduledJob(id="crm", job_type="create_crm_task", entity_type="call", entity_id=event.call_id,
                             run_at=now, status="claimed", version=0, created_at=now, updated_at=now,
                             payload_json={"call_event_id": event.id, "call_id": event.call_id,
                                           "contact_id": "ghlContactAbc"}))
    session.commit()
    job = session.get(ScheduledJob, "crm")
    ghl = MagicMock()
    ghl.create_task.return_value = task_result
    ghl.get_contact.return_value = {"contact": {}}
    flags = MagicMock(system_paused=False, outbound_campaigns_paused=False, cold_lead_campaign_paused=False)
    settings = MagicMock(ghl_field_mark_as_lead=None, ghl_field_ai_lead_assign_to=None, ghl_field_support_ticket_3=None,
                         ghl_field_ai_lead_classification=None, ghl_field_ai_campaign=None)
    with patch.object(crm_jobs, "claim_job", return_value=job), patch.object(crm_jobs, "mark_running"), \
         patch.object(crm_jobs, "complete_job"), patch.object(crm_jobs, "get_worker_id", return_value="w"), \
         patch.object(crm_jobs, "get_settings", return_value=settings), \
         patch.object(crm_jobs, "get_sync_session") as ctx, \
         patch.object(crm_jobs, "_persist_ghl_analysis"), \
         patch("app.core.mode_flags.get_mode_flags", return_value=flags), \
         patch("app.core.app_config.get_config_value", return_value=None), \
         patch("app.core.ai_message_generator.generate_ghl_call_analysis", return_value=analysis(False)), \
         patch("app.core.ai_message_generator._load_admissions_ghl_id", return_value="ADM"), \
         patch("app.services.callback_followup.process_call"), \
         patch("app.adapters.ghl.GHLClient", return_value=ghl):
        ctx.return_value.__enter__ = lambda _: session
        ctx.return_value.__exit__ = MagicMock(return_value=False)
        crm_jobs.create_crm_task("crm")
    created = ghl.create_task.call_args.kwargs
    assert created["title"].startswith("CHECK TRANSFER") and created["assigned_to"] == ROSE["ghl_id"]
    assert len(queued(session)) == emails
    if emails:
        assert queued(session)[0].payload_json["task_id"] == "T9"
