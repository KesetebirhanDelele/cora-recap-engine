"""Spec/57 C5: the approved New Lead wording for the GHL shared voice agent, and the live staff block it carries.

No network, no database, no calls.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.core import shared_voice_content as content
from app.core.shared_voice_content import SECTIONS, build_new_lead_content, parse_template
from app.core.shared_voice_staff import format_days, format_time, staff_block

CT = ZoneInfo("America/Chicago")


def ct(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=CT).astimezone(timezone.utc)


# The live dashboard values read on 2026-12-02 (names and hours; ids shortened).
ADMISSIONS = json.dumps([{"name": "Roselen Flores", "ghl_id": "x"}])
PAYMENTS = json.dumps([{"name": "Taiwo Oludimimu", "ghl_id": "y"}])
ROSTER = json.dumps([
    {"name": "Balakrishna K", "ghl_id": "a", "days": [0, 1, 2, 3, 4], "shift_start": "04:30", "shift_end": "12:30"},
    {"name": "Farhat Beig", "ghl_id": "b", "days": [0, 1, 2, 3, 4], "shift_start": "14:00", "shift_end": "22:00"},
    {"name": "Balamurali Kasula", "ghl_id": "c", "days": [0, 1, 2, 3, 4], "shift_start": "18:00", "shift_end": "02:00"},
    {"name": "Balamurali Kasula", "ghl_id": "c", "days": [5], "shift_start": "09:00", "shift_end": "01:00"},
])
MON = (2026, 12, 7)          # a Monday


def block(when, admissions=ADMISSIONS, payments=PAYMENTS, roster=ROSTER):
    return staff_block(when, admissions, payments, roster)


def on_shift(when) -> str:
    return block(when).splitlines()[-1].split("on shift: ")[1].rstrip(".")


# ── the staff block ────────────────────────────────────────────────────────────

def test_the_block_for_the_live_schedule_on_a_monday_lunchtime():
    assert block(ct(*MON, 12, 15)) == (
        "Shifts (Central):\n"
        "Admissions: Rose Mon-Fri 9a-5p.\n"
        "IPBC/payments: Taiwo Mon-Fri 9a-5p.\n"
        "Support: Balakrishna Mon-Fri 4:30a-12:30p; Farhat Mon-Fri 2p-10p; Balamurali Mon-Fri 6p-2a, Sat 9a-1a.\n"
        "At call start (Mon 12:15 PM) on shift: Rose, Taiwo, Balakrishna."
    )
    assert len(block(ct(*MON, 12, 15))) < 300


@pytest.mark.parametrize("when,expected", [
    (ct(*MON, 8, 59), "Balakrishna"),
    (ct(*MON, 9, 0), "Rose, Taiwo, Balakrishna"),
    (ct(*MON, 16, 45), "Rose, Taiwo, Farhat"),          # exactly 15 minutes left still counts
    (ct(*MON, 16, 46), "Farhat"),                       # less than 15 minutes left: not on shift
    (ct(*MON, 17, 0), "Farhat"),
    (ct(*MON, 19, 0), "Farhat, Balamurali"),
    (ct(2026, 12, 8, 1, 0), "Balamurali"),              # Monday's overnight shift, 1 AM Tuesday
    (ct(2026, 12, 8, 1, 50), "nobody"),                 # 10 minutes before it ends
    (ct(2026, 12, 12, 23, 0), "Balamurali"),            # Saturday 11 PM
    (ct(2026, 12, 13, 0, 30), "Balamurali"),            # Saturday's shift, past midnight
    (ct(2026, 12, 13, 10, 0), "nobody"),                # Sunday
    (ct(2026, 7, 6, 12, 15), "Rose, Taiwo, Balakrishna"),   # daylight saving: same Central hours
])
def test_who_is_on_shift_at_call_start(when, expected):
    assert on_shift(when) == expected


def test_missing_or_broken_settings_never_raise_and_never_invent_support_people():
    for roster in (None, "", "not json", "{}", "[1, 2]"):
        b = staff_block(ct(*MON, 12, 0), None, "garbage", roster)
        assert "Admissions: Rose Mon-Fri 9a-5p." in b and "IPBC/payments: Taiwo Mon-Fri 9a-5p." in b
        assert "Support: schedule unknown." in b and b.endswith("on shift: Rose, Taiwo.")


def test_a_changed_payments_person_follows_the_dashboard():
    b = block(ct(*MON, 12, 0), payments=json.dumps([{"name": "Jackie Smith"}]))
    assert "IPBC/payments: Jackie Mon-Fri 9a-5p." in b and "Taiwo" not in b


def test_the_block_holds_no_ids_or_numbers_that_look_like_phones():
    b = block(ct(*MON, 12, 0))
    assert "ghl" not in b.lower() and not re.search(r"\d{7,}", b)


@pytest.mark.parametrize("hhmm,expected", [
    ("09:00", "9a"), ("12:30", "12:30p"), ("12:00", "12p"), ("00:00", "12a"), ("24:00", "12a"), ("04:30", "4:30a"), ("22:00", "10p"),
])
def test_format_time(hhmm, expected):
    assert format_time(hhmm) == expected


@pytest.mark.parametrize("days,expected", [
    ([0, 1, 2, 3, 4], "Mon-Fri"), ([5], "Sat"), ([5, 6], "Sat,Sun"), ([0, 2, 4], "Mon,Wed,Fri"),
    ([0, 1, 2, 5], "Mon-Wed,Sat"), ([0, 1, 2, 3, 4, 5, 6], "Mon-Sun"), ([4, 0, 0, 9], "Mon,Fri"),
])
def test_format_days(days, expected):
    assert format_days(days) == expected


# ── the approved wording ───────────────────────────────────────────────────────

NOW = ct(2026, 12, 2, 12, 0)


def built():
    return build_new_lead_content(block(NOW), now=NOW)


def test_the_file_has_exactly_the_four_sections_and_the_two_placeholders_where_expected():
    raw = parse_template(content.PROMPT_FILE.read_text(encoding="utf-8"))
    assert sorted(raw) == sorted(SECTIONS)
    marks = {name: re.findall(r"\{\{\w+\}\}", raw[name]) for name in SECTIONS}
    assert marks == {"organization": [], "purpose": [], "script": ["{{STAFF}}"], "facts": ["{{NEXT_ORIENTATION}}"]}


def test_the_built_fields_are_complete_filled_and_short_enough():
    c = built()
    assert c.version == "c5-v3" and c.organization == "Colaberry"
    assert c.purpose == "follow up on your recent interest in Colaberry's Forward Deployed AI Engineer Accelerator"
    for value in (c.organization, c.purpose, c.script, c.facts):
        assert value and "{{" not in value and len(value) <= content.MAX_FIELD_CHARS
    assert "Shifts (Central):" in c.script and "At call start (Wed 12:00 PM)" in c.script
    assert "Next orientation: Monday, December 7, 6:30 to 8:00 PM Central." in c.facts


@pytest.mark.parametrize("fact", [
    "12-week online course", "$0", "$149 a month billed $1,788 once a year", "$199 a month, cancel anytime",
    "$20 a month for Claude Code", "$10 a month for API use", "No scholarships",
    "training.colaberry.com/start-free", "support@colaberry.com", "Data Analytics bootcamp is closed",
])
def test_the_confirmed_facts_are_all_there(fact):
    assert fact in built().facts


@pytest.mark.parametrize("rule", [
    "try the transfer ONCE", "Never retry the transfer", "at least 15 minutes left", "\"At call start\" line",
    "Nobody on shift for their topic: do not transfer", "book it with the booking tool", "read the number back",
    "support@colaberry.com", "Never promise a job", "at least 18", "book it only after they say yes",
    "never say a person is on the way unless a transfer connected",
])
def test_the_call_rules_are_all_there(rule):
    assert rule in built().script


def test_no_phone_number_and_no_open_house_or_text_offer_in_the_wording():
    c = built()
    text = " ".join([c.script, c.facts])
    assert not re.search(r"\+1\d{10}|\b\d{3}[-. ]\d{3}[-. ]\d{4}\b", text)
    assert "Open House" not in text and "text you" not in text.lower()


@pytest.mark.parametrize("bad", [
    "## organization\nA\n## purpose\nB\n## script\nC\n",                                  # a section missing
    "## organization\nA\n## purpose\nB\n## script\nC\n## facts\n\n",                       # empty
    "## organization\nA\n## purpose\nB\n## script\nC\n## facts\nD\n## extra\nE\n",           # unexpected
    "Notes for staff\n## organization\nA\n## purpose\nB\n## script\nC\n## facts\nD\n",      # text before
])
def test_a_broken_prompt_file_is_refused(bad):
    with pytest.raises(ValueError):
        parse_template(bad)


def test_windows_line_endings_are_accepted():
    assert parse_template("## organization\r\nA\r\n## purpose\r\nB\r\n## script\r\nC\r\n## facts\r\nD\r\n")["facts"] == "D"


def test_an_empty_staff_block_an_unfilled_placeholder_and_an_over_long_field_are_refused():
    base = {"organization": "O", "purpose": "P", "script": "S {{STAFF}}", "facts": "F"}
    with pytest.raises(ValueError, match="staff block"):
        build_new_lead_content("  ", template=base)
    with pytest.raises(ValueError, match="unfilled placeholder"):
        build_new_lead_content("x", template=dict(base, facts="F {{SOMETHING}}"))
    with pytest.raises(ValueError, match="longer than"):
        build_new_lead_content("x", template=dict(base, facts="F" * (content.MAX_FIELD_CHARS + 1)))


# ── in the dial job ────────────────────────────────────────────────────────────

def _config(values: dict[str, str]):
    return patch("app.core.app_config.get_str", side_effect=lambda key, s, st, fallback="": values.get(key, fallback))


def test_the_job_reads_the_payments_person_from_the_key_the_settings_page_saves():
    from app.worker.jobs.outbound_jobs import _shared_agent_staff_block

    with _config({"ipbc_payment_assistants": json.dumps([{"name": "Jackie Smith"}]),
                  "ipbc_assistants": json.dumps([{"name": "Old Person"}]),
                  "admissions_assistants": ADMISSIONS, "support_staff_roster": ROSTER}):
        b = _shared_agent_staff_block(MagicMock(), SimpleNamespace())
    assert "IPBC/payments: Jackie" in b and "Old Person" not in b and "Farhat" in b


def test_the_job_falls_back_to_the_older_payments_key():
    from app.worker.jobs.outbound_jobs import _shared_agent_staff_block

    with _config({"ipbc_assistants": json.dumps([{"name": "Old Person"}])}):
        assert "IPBC/payments: Old" in _shared_agent_staff_block(MagicMock(), SimpleNamespace())


def test_the_dial_job_hands_over_the_approved_wording_with_the_staff_block():
    from tests.unit.test_new_lead_shared_agent_routing import PHONE, _flags, _job, _run

    m = _run(_job(), _flags())
    request = m.handoff.call_args.args[3]
    assert "Shifts (Central):" in request.script and "At call start (" in request.script
    assert "Forward Deployed AI Engineer Accelerator" in request.facts and "{{" not in request.script + request.facts
    assert PHONE not in request.script + request.facts + request.purpose


def test_a_broken_wording_file_is_surfaced_and_nothing_is_sent_or_dialled():
    from tests.unit.test_new_lead_shared_agent_routing import _flags, _job, _run

    with patch("app.core.shared_voice_content.build_new_lead_content", side_effect=ValueError("unfilled placeholder")):
        m = _run(_job(), _flags())
    m.handoff.assert_not_called()
    m.synthflow.assert_not_called()
    assert m.exception.call_args.kwargs["type"] == "shared_voice_handoff_failed"
    assert m.exception.call_args.kwargs["severity"] == "critical"
    m.fail.assert_called_once()


@pytest.mark.parametrize("campaign", ["New Lead", "Cold Lead"])
def test_call_wording_never_says_free_except_inside_the_web_address(campaign):
    """Kes, 2026-12-04: "free" is a banned word (TWC). It may appear only as part of training.colaberry.com/start-free."""
    import re

    from app.core.offer import FREE_WORD_RULE
    from app.core.shared_voice_content import build_content

    c = build_content(campaign, "Staff on shift now: test line")
    for field in (c.organization, c.purpose, c.script, c.facts):
        assert not re.search(r"(?i)\bfree\b", field.replace(FREE_WORD_RULE, "").replace("training.colaberry.com/start-free", "")), field
    assert "training.colaberry.com/start-free" in c.script + c.facts
