"""Spec/50 addendum 2026-12-16: deterministic callback-request detection and time extraction on a voice call transcript.

Cases are the real GHL shared voice agent wording seen 2026-12-04..12-15 (names changed where it does not matter).
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core import callback_followup as cf
from app.core import callback_request as cr

GBENGA = """bot:Hi GBENGA, this is Colaberry's AI assistant. You can say "stop calling" at any time. Am I speaking with GBENGA?
human:Mhmm.
bot:Thanks for confirming. I'm reaching out to check in about your earlier interest.
human:What is the cost implication?
bot:Full access is one hundred forty-nine dollars a month billed once a year.
human:Please call me back I want to pick up your call. Thank you.
bot:No problem, GBENGA. I'll set up a callback for you so our team can reach out."""

# GHL splits one sentence over lines with the agent talking in between
DELICIA = """bot:Hi
human:Please
bot:Delicia, this
human:call me. How are you, miss?"""

PATRICK = """bot:Patrick, just checking in - are you still there?
human:Can I speak to human being? This is about you are talking about education.
human:It's"""


def test_a_plain_call_me_back_is_a_request():
    assert cr.find_request(GBENGA).lower() == "call me back"


def test_a_request_split_over_ghl_lines_is_found():
    assert cr.find_request(DELICIA).lower().startswith("please call")


def test_asking_for_a_human_is_a_request():
    assert "speak to human" in cr.find_request(PATRICK).lower()


@pytest.mark.parametrize("line", [
    "Tomorrow at six. PM. Central Time. Can you call me then?",
    "Can someone call me tomorrow?",
    "Give me a call later.",
    "Have someone call me please.",
    "I'm driving right now, call me later.",
    "I would like to talk to admissions.",
    "Could you call me on Friday?",
])
def test_request_wordings(line):
    assert cr.find_request(f"bot:Hi\nhuman:{line}")


@pytest.mark.parametrize("line", [
    "Not interested. Don't call me anymore.",
    "Stop calling. Stop calling.",
    "No. Stop calling.",
    "I'll call you back.",                         # the lead will call; nobody needs to call them
    "I will call you later.",
    "Let me call you back when I'm free.",
    "No need to call me back.",
    "I don't want to speak to a person.",
    "Yes.",
    "What is the cost?",
    "We'll talk later.",
    "(unintelligible audio)",
    # phone menus that reached a "completed" call (Synthflow, 2026-11-09..15)
    "You have selected an invalid option too many times. Please call back and try again.",
    "If you are a new patient and would like to speak to someone about our services or make a new patient appointment, "
    "press one.",
])
def test_not_a_request(line):
    assert cr.find_request(f"bot:Hi\nhuman:{line}") == ""


def test_the_agent_saying_call_back_is_not_the_lead_asking():
    assert cr.find_request("bot:I'll set up a callback. Please call me back if you need to.\nhuman:Okay.") == ""


def test_time_tomorrow_at_six_pm_with_gh_punctuation():
    day, clock, note = cr.requested_day_clock("human:Please call me back.\nbot:When?\nhuman:Tomorrow at six. PM. Central Time.")
    assert (day, clock) == ("tomorrow", "18:00")
    assert "Tomorrow at six" in note


@pytest.mark.parametrize("words,expected", [
    ("Call me Friday at 10 am", ("friday", "10:00")),
    ("call me next Monday at 2:30 pm", ("monday", "14:30")),
    ("call me back tonight at seven", ("today", "")),          # "tonight" gives the day; "seven" alone is not a clock
    ("call me at five in the afternoon", ("", "17:00")),
    ("call me today at noon", ("today", "12:00")),
    ("call me back later", ("", "")),
    ("call me back at 5", ("", "")),                            # a bare hour is never guessed
])
def test_time_extraction(words, expected):
    day, clock, _ = cr.requested_day_clock(f"human:{words}")
    assert (day, clock) == expected


def test_extracted_time_resolves_to_a_date_in_code():
    started = datetime(2026, 12, 11, 17, 59, tzinfo=timezone.utc)          # Fri 11:59 AM Central
    day, clock, _ = cr.requested_day_clock("human:Call me tomorrow at 6 pm")
    assert cf.resolve_day_clock(day, clock, started) == "2026-12-12T18:00"
    day, clock, _ = cr.requested_day_clock(GBENGA)
    assert cf.resolve_day_clock(day, clock, started) is None             # no time said: the staff member is emailed instead
