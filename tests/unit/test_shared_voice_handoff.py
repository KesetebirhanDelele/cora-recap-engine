"""Spec/57 C2: handing a call to the GHL shared voice agent (write four fields, facts last, at most once per job).

No network, no real GHL, no calls: a fake GHL client and an in-memory SQLite database.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.ghl import GHLClient, GHLError
from app.config.settings import Settings
from app.models.base import Base
from app.models.shared_voice_handoff import SharedVoiceHandoff
from app.services import shared_voice_handoff as svc
from app.services.shared_voice_handoff import HandoffRequest, hand_off_call

PHONE = "+19592022210"
GHL_ID = "nggGZQByw53cbL8ws9Xg"
LIVE = SimpleNamespace(shadow_mode_enabled=False, ghl_writes_enabled=True)

FIELDS = [
    {"id": "f-purpose", "name": "call_purpose", "fieldKey": "contact.call_purpose"},
    {"id": "f-org", "name": "call_organization", "fieldKey": "contact.call_organization"},
    {"id": "f-script", "name": "call_script", "fieldKey": "contact.call_script"},
    {"id": "f-facts", "name": "call_facts", "fieldKey": "contact.call_facts"},
]


class FakeGhl:
    """Stands in for GHLClient. Records every call; keeps written values so the read-back is real."""

    def __init__(self, *, contact_phone=PHONE, fields=None, truncate_facts=False, write_error=None, found=True):
        self.contact = {"id": GHL_ID, "phone": contact_phone, "customFields": []}
        self.fields = FIELDS if fields is None else fields
        self.truncate_facts = truncate_facts
        self.write_error = write_error
        self.found = found
        self.lookups: list[dict] = []
        self.writes: list[dict] = []          # each: {"contact_id", "updates"(ordered list of (id, value))}

    def find_contact_exact(self, *, phone="", email=""):
        self.lookups.append({"phone": phone, "email": email})
        return {"id": GHL_ID} if self.found else None

    def get_contact(self, contact_id):
        return {"contact": dict(self.contact, customFields=list(self.contact["customFields"]))}

    def get_location_fields(self):
        return self.fields

    def update_contact_fields(self, contact_id, updates, *, mode_flags=None):
        assert mode_flags is not None and mode_flags.ghl_writes_enabled, "live write needs the live flag"
        if self.write_error:
            raise self.write_error
        self.writes.append({"contact_id": contact_id, "updates": list(updates.items())})
        stored = {f["id"]: f for f in self.contact["customFields"]}
        for fid, value in updates.items():
            if fid == "f-facts" and self.truncate_facts:
                value = value[:20]
            stored[fid] = {"id": fid, "value": value}
        self.contact["customFields"] = list(stored.values())
        return {}


@pytest.fixture
def session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    with Session(eng) as sess:
        yield sess
    eng.dispose()


def req(**kw) -> HandoffRequest:
    base = dict(job_id="job-1", purpose="tell the lead about the program", organization="Colaberry",
                script="Say hello.", facts="Program starts Monday.", contact_id=PHONE, campaign_name="New Lead")
    base.update(kw)
    return HandoffRequest(**base)


def rows(session):
    return session.scalars(select(SharedVoiceHandoff)).all()


# ── pure helpers ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("+19592022210", "+19592022210"), ("+1 (959) 202-2210", "+19592022210"), ("959-202-2210", "+19592022210"),
    ("19592022210", "+19592022210"), ("", None), ("12345", None), ("+123", None), ("abc", None),
])
def test_normalize_phone(raw, expected):
    assert svc.normalize_phone(raw) == expected


def test_reference_format_is_the_one_the_ghl_prompt_recognises():
    ref = svc.new_reference(datetime(2026, 12, 2, 15, 4, 5, tzinfo=timezone.utc))
    assert re.fullmatch(r"SVC-20261202150405-[0-9a-f]{6}", ref)
    assert svc.new_reference() != svc.new_reference()


def test_facts_end_with_the_reference_line():
    out = svc.facts_with_reference("A. B.  \n", "SVC-1")
    assert out == "A. B.\n\n(Internal reference, never read aloud: SVC-1)"


@pytest.mark.parametrize("kw,code", [
    (dict(facts=" "), "facts_required"), (dict(purpose=""), "purpose_required"),
    (dict(organization=""), "organization_required"), (dict(job_id=""), "job_id_required"),
    (dict(contact_id="", phone=""), "contact_or_phone_required"), (dict(script="x" * 4001), "script_too_long"),
])
def test_request_problems(kw, code):
    assert code in svc.request_problems(req(**kw))


# ── the two locks ──────────────────────────────────────────────────────────────

def test_shadow_mode_writes_nothing_and_records_nothing(session):
    ghl = FakeGhl()
    res = hand_off_call(session, ghl, SimpleNamespace(shadow_mode_enabled=True, ghl_writes_enabled=True), req())
    assert res.status == "shadow" and ghl.writes == [] and ghl.lookups == [] and rows(session) == []


def test_ghl_writes_not_live_is_also_shadow(session):
    ghl = FakeGhl()
    res = hand_off_call(session, ghl, SimpleNamespace(shadow_mode_enabled=False, ghl_writes_enabled=False), req())
    assert res.status == "shadow" and ghl.writes == [] and rows(session) == []


def test_flags_missing_the_fields_fail_closed_to_shadow(session):
    ghl = FakeGhl()
    assert hand_off_call(session, ghl, SimpleNamespace(), req()).status == "shadow"
    assert ghl.writes == []


# ── happy path ─────────────────────────────────────────────────────────────────

def test_phone_shaped_contact_is_looked_up_by_exact_phone_and_fields_are_written_facts_last(session):
    ghl = FakeGhl()
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "handed_to_ghl" and res.verified_written is True and res.contact_id == GHL_ID
    assert ghl.lookups == [{"phone": PHONE, "email": ""}]
    assert len(ghl.writes) == 1
    order = [fid for fid, _ in ghl.writes[0]["updates"]]
    assert order == ["f-purpose", "f-org", "f-script", "f-facts"]            # facts LAST
    facts = dict(ghl.writes[0]["updates"])["f-facts"]
    assert facts.startswith("Program starts Monday.") and facts.endswith(f"{res.reference})")
    assert re.fullmatch(r"SVC-\d{14}-[0-9a-f]{6}", res.reference)
    (row,) = rows(session)
    assert (row.job_id, row.reference, row.contact_id, row.status, row.verified_written, row.error) == (
        "job-1", res.reference, GHL_ID, "handed_to_ghl", True, None)
    assert row.written_at is not None and row.campaign_name == "New Lead"


def test_ghl_contact_id_is_used_directly_without_a_lookup(session):
    ghl = FakeGhl()
    res = hand_off_call(session, ghl, LIVE, req(contact_id=GHL_ID))
    assert res.status == "handed_to_ghl" and ghl.lookups == []


def test_ghl_id_plus_matching_phone_in_any_format_passes(session):
    ghl = FakeGhl()
    assert hand_off_call(session, ghl, LIVE, req(contact_id=GHL_ID, phone="959-202-2210")).status == "handed_to_ghl"


def test_field_matched_by_key_when_name_differs(session):
    fields = [{"id": f["id"], "name": "Label " + f["name"], "fieldKey": f["fieldKey"]} for f in FIELDS]
    assert hand_off_call(session, FakeGhl(fields=fields), LIVE, req()).status == "handed_to_ghl"


# ── at most once per job ───────────────────────────────────────────────────────

def test_replaying_the_same_job_never_writes_again(session):
    ghl = FakeGhl()
    first = hand_off_call(session, ghl, LIVE, req())
    second = hand_off_call(session, ghl, LIVE, req())
    assert first.status == "handed_to_ghl" and second.status == "already_handed"
    assert second.reference == first.reference and len(ghl.writes) == 1 and len(rows(session)) == 1


def test_replay_of_an_old_job_does_not_write_even_when_a_newer_call_overwrote_the_facts(session):
    """The row, not GHL's current value, is the record that this job was handed off."""
    ghl = FakeGhl()
    first = hand_off_call(session, ghl, LIVE, req(job_id="job-1"))
    hand_off_call(session, ghl, LIVE, req(job_id="job-2"))           # a newer call replaced call_facts in GHL
    assert len(ghl.writes) == 2
    replay = hand_off_call(session, ghl, LIVE, req(job_id="job-1"))
    assert replay.status == "already_handed" and replay.reference == first.reference and len(ghl.writes) == 2


def test_a_different_job_for_the_same_lead_is_a_new_handoff_with_a_new_reference(session):
    ghl = FakeGhl()
    a = hand_off_call(session, ghl, LIVE, req(job_id="job-1"))
    b = hand_off_call(session, ghl, LIVE, req(job_id="job-2"))
    assert a.reference != b.reference and len(ghl.writes) == 2


def test_losing_the_claim_to_another_worker_writes_nothing(session):
    ghl = FakeGhl()
    with patch.object(session, "commit", side_effect=IntegrityError("x", {}, Exception("dup"))):
        res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "in_progress" and ghl.writes == []


def test_a_fresh_pending_row_belongs_to_a_live_worker_and_is_left_alone(session):
    ghl = FakeGhl()
    session.add(SharedVoiceHandoff(id="r1", job_id="job-1", reference="SVC-A", contact_id=GHL_ID, status="pending",
                                   created_at=datetime.now(timezone.utc)))
    session.commit()
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "in_progress" and ghl.writes == []


def _stale_row(session, status="pending", reference="SVC-OLD-000001"):
    session.add(SharedVoiceHandoff(id="r1", job_id="job-1", reference=reference, contact_id=GHL_ID, status=status,
                                   created_at=datetime.now(timezone.utc) - timedelta(minutes=10)))
    session.commit()


def test_stale_pending_whose_write_had_landed_is_reconciled_without_a_second_write(session):
    ghl = FakeGhl()
    ghl.contact["customFields"] = [{"id": "f-facts", "value": "x\n\n(Internal reference, never read aloud: SVC-OLD-000001)"}]
    _stale_row(session)
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "already_handed" and ghl.writes == []
    (row,) = rows(session)
    assert row.status == "handed_to_ghl" and row.verified_written is True


def test_stale_pending_whose_write_never_landed_is_written_with_the_same_reference(session):
    ghl = FakeGhl()
    _stale_row(session)
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "handed_to_ghl" and res.reference == "SVC-OLD-000001" and len(ghl.writes) == 1
    assert "SVC-OLD-000001" in dict(ghl.writes[0]["updates"])["f-facts"]


def test_a_failed_row_is_retried_with_the_same_reference_when_nothing_landed(session):
    ghl = FakeGhl()
    _stale_row(session, status="failed")
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "handed_to_ghl" and res.reference == "SVC-OLD-000001" and len(rows(session)) == 1


# ── failures ───────────────────────────────────────────────────────────────────

def test_truncated_write_is_reported_not_hidden(session):
    ghl = FakeGhl(truncate_facts=True)
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "handed_to_ghl" and res.verified_written is False and res.reasons == ["readback_mismatch"]
    (row,) = rows(session)
    assert row.verified_written is False and row.error == "readback_mismatch"


def test_ghl_error_on_write_is_a_failed_row_with_a_code_and_no_response_text(session):
    ghl = FakeGhl(write_error=GHLError("GHL HTTP 422 /contacts/x | phone +19592022210 bad", status_code=422))
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "failed" and res.reasons == ["GHLError:422"]
    (row,) = rows(session)
    assert row.status == "failed" and row.error == "GHLError:422" and "9592022210" not in (row.error or "")


def test_missing_custom_field_is_failed_and_nothing_is_written(session):
    ghl = FakeGhl(fields=FIELDS[:3])
    res = hand_off_call(session, ghl, LIVE, req())
    assert res.status == "failed" and res.reasons == ["custom_fields_missing"] and ghl.writes == []


@pytest.mark.parametrize("ghl_kw,request_kw,code", [
    (dict(found=False), {}, "contact_not_found_by_phone"),
    (dict(contact_phone=""), {}, "no_phone_number"),
    (dict(contact_phone="+15550001111"), dict(contact_id=GHL_ID, phone=PHONE), "phone_mismatch"),
    ({}, dict(contact_id="+123"), "lookup_phone_invalid"),
])
def test_unreachable_or_wrong_contact_is_refused_with_no_row_and_no_write(session, ghl_kw, request_kw, code):
    ghl = FakeGhl(**ghl_kw)
    res = hand_off_call(session, ghl, LIVE, req(**request_kw))
    assert res.status == "refused" and res.reasons == [code] and ghl.writes == [] and rows(session) == []


def test_invalid_request_is_refused_before_anything_is_asked_of_ghl(session):
    ghl = FakeGhl()
    res = hand_off_call(session, ghl, LIVE, req(facts=""))
    assert res.status == "refused" and "facts_required" in res.reasons and ghl.lookups == [] and ghl.writes == []


def test_the_table_never_holds_the_phone_number(session):
    hand_off_call(session, FakeGhl(), LIVE, req())
    (row,) = rows(session)
    blob = " ".join(str(getattr(row, c.name)) for c in SharedVoiceHandoff.__table__.columns)
    assert "9592022210" not in blob


# ── the new GHL client method ──────────────────────────────────────────────────

def _client(body):
    s = Settings(_env_file=None, ghl_api_key="k", ghl_location_id="loc-1", ghl_retry_max=0, ghl_timeout_seconds=5)
    http = MagicMock(spec=httpx.Client)
    resp = MagicMock(spec=httpx.Response, status_code=200, content=b"x")
    resp.json.return_value = body
    http.request.return_value = resp
    return GHLClient(settings=s, _http=http), http


def test_find_contact_exact_uses_the_duplicate_check_with_the_exact_number():
    client, http = _client({"contact": {"id": "abc"}})
    assert client.find_contact_exact(phone=PHONE) == {"id": "abc"}
    args, kwargs = http.request.call_args
    assert args[0] == "GET" and args[1] == "/contacts/search/duplicate"
    assert kwargs["params"] == {"locationId": "loc-1", "number": PHONE}


def test_find_contact_exact_by_email_and_not_found_is_none():
    client, http = _client({})
    assert client.find_contact_exact(email="a@b.co") is None
    assert http.request.call_args.kwargs["params"] == {"locationId": "loc-1", "email": "a@b.co"}


def test_find_contact_exact_needs_a_phone_or_an_email():
    client, _ = _client({})
    with pytest.raises(ValueError):
        client.find_contact_exact()
