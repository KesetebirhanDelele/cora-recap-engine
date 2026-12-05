"""GHL cannot dial invalid numbers or numbers outside the US (Kes, 2026-12-04). Cora checks first and never hands such a
call over. Made-up 555 numbers only: the repo is public."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.core import phone_region as pr
from app.models.scheduled_job import ScheduledJob
from app.services.shared_voice_handoff import hand_off_call, is_not_dialable, resolve_ghl_contact
from tests.unit.test_shared_voice_handoff import (  # noqa: F401 - fixture
    LIVE,
    FakeGhl,
    req,
    rows,
    session,
)

US_ONLY = pr.parse_allowed(None)
US_NUM, CA_NUM, JM_NUM, PR_NUM, BAD_NUM = "+12025550143", "+16045550143", "+18765550143", "+17875550143", "+11235550100"


# ── the rule ──
@pytest.mark.parametrize("phone,expected", [
    (US_NUM, ""), ("(202) 555-0143", ""), ("+19592022210", ""),
    (CA_NUM, "phone_outside_callable_countries:CA"), ("+14035550143", "phone_outside_callable_countries:CA"),
    (JM_NUM, "phone_outside_callable_countries:JM"), (PR_NUM, "phone_outside_callable_countries:PR"),
    (BAD_NUM, "phone_invalid"), ("+1202555", "phone_invalid"), ("", "phone_invalid"), ("not a number", "phone_invalid"),
])
def test_only_valid_us_numbers_are_dialable_by_default(phone, expected):
    assert pr.not_dialable_reason(phone, US_ONLY) == expected


def test_allowing_canada_is_a_setting_and_invalid_stays_invalid():
    both = pr.parse_allowed("US, ca")
    assert both == frozenset({"US", "CA"})
    assert pr.not_dialable_reason(CA_NUM, both) == "" and pr.not_dialable_reason(BAD_NUM, both) == "phone_invalid"
    assert pr.not_dialable_reason(JM_NUM, both).endswith(":JM")


@pytest.mark.parametrize("raw", [None, "", " , "])
def test_a_blank_setting_means_us_only_never_everyone(raw):
    assert pr.parse_allowed(raw) == frozenset({"US"})


def test_the_code_never_carries_the_number():
    assert CA_NUM[2:] not in pr.not_dialable_reason(CA_NUM, US_ONLY)


# ── the handoff ──
@pytest.mark.parametrize("phone,code", [(CA_NUM, "phone_outside_callable_countries:CA"), (BAD_NUM, "phone_invalid")])
def test_a_number_ghl_cannot_dial_is_never_handed_over(session, phone, code):  # noqa: F811
    ghl = FakeGhl(contact_phone=phone)
    res = hand_off_call(session, ghl, LIVE, req(contact_id=phone))
    assert res.status == "not_dialable" and res.reasons == [code] and res.contact_id
    assert ghl.writes == [] and rows(session) == []            # nothing written, no handoff row, no 36-hour wait


def test_the_number_on_the_ghl_contact_is_the_one_checked(session):  # noqa: F811
    ghl = FakeGhl(contact_phone=CA_NUM)
    res = hand_off_call(session, ghl, LIVE, req(contact_id="ghl-id-1"))   # GHL id given: no lookup by phone
    assert res.status == "not_dialable"


def test_a_us_number_is_still_handed_over_and_canada_goes_through_when_allowed(session):  # noqa: F811
    assert hand_off_call(session, FakeGhl(contact_phone=US_NUM), LIVE, req(contact_id=US_NUM)).status == "handed_to_ghl"
    res = hand_off_call(session, FakeGhl(contact_phone=CA_NUM), LIVE, req(job_id="job-2", contact_id=CA_NUM),
                        callable_regions=pr.parse_allowed("US,CA"))
    assert res.status == "handed_to_ghl"


def test_other_contact_problems_are_still_refused_not_skipped():
    _, problems = resolve_ghl_contact(FakeGhl(found=False), req(contact_id=US_NUM), US_ONLY)
    assert problems == ["contact_not_found_by_phone"] and not is_not_dialable(problems)


def test_without_regions_the_contact_check_is_unchanged_for_the_preflight():
    cid, problems = resolve_ghl_contact(FakeGhl(contact_phone=CA_NUM), req(contact_id=CA_NUM))
    assert cid and problems == []


# ── the dial job closes its own running job ──
def test_the_running_dial_job_ends_cancelled(session):  # noqa: F811
    from app.worker.jobs.outbound_jobs import _cancel_running_job

    now = datetime.now(timezone.utc)
    job = ScheduledJob(id=str(uuid.uuid4()), job_type="launch_outbound_call", entity_type="lead", entity_id="x",
                       run_at=now, status="running", payload_json={}, version=3, created_at=now, updated_at=now)
    session.add(job)
    session.commit()
    _cancel_running_job(session, job)
    session.commit()
    got = session.scalars(select(ScheduledJob).where(ScheduledJob.id == job.id)).one()
    assert got.status == "cancelled" and got.version == 4
