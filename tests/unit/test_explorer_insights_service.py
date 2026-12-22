"""Unit tests for the Explorer insights service and job (spec/60). No database, GHL or OpenAI."""
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app.core import call_gate as cg
from app.services import explorer_insights as svc

TX = "Hello this is Rose from Colaberry calling about the program. " * 5 + "Yes I'm interested, I will join the open house."


class FakeGHL:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def search_contacts(self, filters, page_limit=100, search_after=None):
        tag = filters[0]["value"][0]
        self.calls.append((tag, search_after))
        idx = 0 if search_after is None else search_after[0]
        return {"contacts": self.pages.get(tag, [[]])[idx]}


def _c(cid, nxt=None, **kw):
    return {"id": cid, "searchAfter": nxt, **kw}


def test_fetch_explorers_pages_and_merges_both_tags():
    full = [_c(f"a{i}", [1, f"a{i}"]) for i in range(100)]
    ghl = FakeGHL({"ai explorer": [full, [_c("a100"), _c("shared")]], "ai-explorer": [[_c("shared"), _c("b1")]]})
    out = svc.fetch_explorers(ghl)
    assert len(out) == 103 and "b1" in out and "shared" in out
    assert ("ai explorer", [1, "a99"]) in ghl.calls


def test_contact_facts_stop_soft_and_stage():
    tags = cg.parse_tags(None)
    stop = svc.contact_facts({"id": "x", "tags": ["Do Not Contact", "not interested"], "phone": "+1 (214) 555-0101"},
                             "LOC", tags)
    assert stop["stop_reason"] and not stop["soft_no_tag"] and stop["phone10"] == "2145550101"
    assert stop["link"].endswith("/location/LOC/contacts/detail/x")
    soft = svc.contact_facts({"id": "y", "tags": ["not interested", "ent-stage-explorer"]}, "LOC", tags)
    assert soft["soft_no_tag"] and not soft["stop_reason"] and soft["stage"] == "ent-stage-explorer"
    dnd = svc.contact_facts({"id": "z", "tags": [], "dnd": True, "firstName": "Ann", "lastName": "Lee"}, "LOC", tags)
    assert dnd["stop_reason"] and dnd["name"] == "Ann Lee"
    assert "not interested" in soft["staff_tags"]


def _call(rule=None, transcript=TX):
    return {"source": "staff_call", "source_id": "s1", "ghl_contact_id": "c1",
            "call_time": datetime(2026, 10, 1, tzinfo=timezone.utc), "direction": "outbound", "caller": "staff",
            "rep_user_id": "r", "duration_seconds": 300, "transcript": transcript, "rule_reason": rule}


def test_rule_settled_call_never_reaches_ai():
    reader = MagicMock()
    row = svc.analyse_call(_call(rule="voicemail"), reader, "gpt-4o")
    reader.assert_not_called()
    assert row["no_conversation_reason"] == "voicemail" and not row["real_conversation"] and row["model"] is None


def test_ai_read_decides_intent():
    facts = {"real_conversation": "yes", "next_step": "open_house", "next_step_quote": "I will join the open house",
             "open_house": "signed_up", "quote": "Yes I'm interested"}
    row = svc.analyse_call(_call(), lambda d, t: facts, "gpt-4o")
    assert row["final_intent"] == "interested" and row["open_house"] == "signed_up" and row["real_conversation"]
    assert row["prompt_version"] == svc.ei.PROMPT_VERSION and row["model"] == "gpt-4o"


def test_ai_failure_is_stored_as_error_for_retry():
    def boom(d, t):
        raise TimeoutError("slow")
    row = svc.analyse_call(_call(), boom, "gpt-4o")
    assert row["error"].startswith("TimeoutError") and row["final_intent"] is None


def test_cycle_skips_when_flag_off(monkeypatch):
    monkeypatch.setattr("app.core.app_config.get_bool", lambda *a, **k: False)
    out = svc.run_insights_cycle(MagicMock(), MagicMock())
    assert out["status"] == "skipped"


def test_dry_run_counts_without_ai_or_writes(monkeypatch):
    monkeypatch.setattr("app.core.app_config.get_int", lambda *a, **k: 200)
    monkeypatch.setattr("app.core.app_config.get_str", lambda *a, **k: "gpt-4o")
    monkeypatch.setattr(svc, "candidate_calls", lambda *a: [_call(rule="no_answer"), _call()])
    saved = []
    monkeypatch.setattr(svc, "save_row", lambda s, r: saved.append(r))
    reader = MagicMock()
    out = svc.run_insights_cycle(MagicMock(), MagicMock(), dry_run=True, contacts={"c1": {}}, reader=reader)
    assert out["settled_by_rules"] == 1 and out["sent_to_ai"] == 1 and not saved
    reader.assert_not_called()


def test_apply_stores_each_call_and_counts(monkeypatch):
    monkeypatch.setattr("app.core.app_config.get_bool", lambda *a, **k: True)
    monkeypatch.setattr("app.core.app_config.get_int", lambda *a, **k: 200)
    monkeypatch.setattr("app.core.app_config.get_str", lambda *a, **k: "gpt-4o")
    monkeypatch.setattr(svc, "candidate_calls", lambda *a: [_call(rule="no_answer"), _call()])
    saved = []
    monkeypatch.setattr(svc, "save_row", lambda s, r: saved.append(r))
    session = MagicMock()
    out = svc.run_insights_cycle(session, MagicMock(), contacts={"c1": {}},
                                 reader=lambda d, t: {"real_conversation": "yes"})
    assert len(saved) == 2 and out["conversations"] == 1 and session.commit.call_count == 2


def test_next_run_is_next_1400_utc():
    from app.worker.jobs.explorer_insights_jobs import next_run_at
    assert next_run_at(datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 22, 14, tzinfo=timezone.utc)
    assert next_run_at(datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 23, 14, tzinfo=timezone.utc)


def test_job_is_registered():
    from app.worker import main
    assert main._JOB_QUEUE_ATTRS["explorer_insights_daily"] == "rq_quality_queue"
    assert main._JOB_TIMEOUT_SECONDS["explorer_insights_daily"] == 2400
    assert "explorer_insights_daily" in main.get_job_registry()


def test_viewer_can_read_report_paths():
    from app.api.access import VIEWER_GET_PATHS
    for p in ("/dashboard/explorer-insights", "/dashboard/explorer-insights/calls.csv",
              "/dashboard/explorer-insights/people.csv"):
        assert p in VIEWER_GET_PATHS


@pytest.mark.parametrize("col", ["transcript", "phone", "lead_phone"])
def test_csv_columns_hold_no_transcript_or_phone(col):
    assert col not in svc.ei.CALL_CSV_COLUMNS and col not in svc.ei.PEOPLE_CSV_COLUMNS
