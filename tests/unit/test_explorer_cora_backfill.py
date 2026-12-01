"""One-time cora_ai catch-up (spec/49 addendum). Pure logic: the judge is a stub, no network or database."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services import explorer_cora_backfill as back

LIVE = "bot: Hi, this is Cora.\nhuman: Yes this is me, call me tomorrow."
SILENT = "bot: Hi, this is Cora.\nbot: Are you there?"
GREETING = "bot: Hi.\nhuman: Please leave a message after the tone."


def _at(day, hour=12):
    return datetime(2026, 11, day, hour, 0, tzinfo=back.CUTOFF.tzinfo)


def _call(at, transcript=LIVE, reason="human_goodbye", status="completed", cid=None, phone="+15550001111"):
    return back.CoraCall(cid, phone, at, reason, status, transcript)


def _build(per, staff=frozenset(), unjudged=None, cora=lambda t: True, rose=lambda t: False):
    return back.build_cora_rows(per, set(staff), unjudged or {}, cora, rose)


def test_one_row_per_contact_for_the_latest_live_call():
    stats = _build({"c1": [_call(_at(20)), _call(_at(27)), _call(_at(23))]})
    assert stats.rows == [{"ghl_contact_id": "c1", "last_connected_call_at": "2026-11-27T18:00:00Z",
                           "reached": True, "call_outcome": "reached", "caller": "cora_ai"}]
    assert stats.calls_judged == 1


@pytest.mark.parametrize("call", [
    _call(_at(27), reason="voicemail", status="hangup_on_voicemail"),
    _call(_at(27), transcript=SILENT, reason="undefined", status="no-answer"),
    _call(_at(27), transcript=GREETING),
    _call(_at(27), transcript=""),
])
def test_voicemails_and_no_answers_never_make_a_row(call):
    stats = _build({"c1": [call]})
    assert stats.rows == [] and stats.calls_judged == 0


def test_a_later_voicemail_is_ignored_in_favour_of_the_earlier_live_call():
    stats = _build({"c1": [_call(_at(20)), _call(_at(27), reason="voicemail", status="hangup_on_voicemail")]})
    assert stats.rows[0]["last_connected_call_at"].startswith("2026-11-20")


def test_a_newer_call_the_judge_rejects_falls_back_to_the_older_live_one():
    verdicts = {"human: this is a machine": False, LIVE: True}
    stats = _build({"c1": [_call(_at(20)), _call(_at(27), transcript="human: this is a machine")]}, cora=verdicts.get)
    assert stats.rows[0]["last_connected_call_at"].startswith("2026-11-20")
    assert stats.calls_judged == 2


def test_judge_failure_never_counts_and_never_falls_back_to_an_older_call():
    stats = _build({"c1": [_call(_at(20)), _call(_at(27))]}, cora=lambda t: None)
    assert stats.rows == [] and stats.judge_failures == 1 and stats.calls_judged == 1


def test_a_contact_rose_or_taiwo_reached_is_never_cora():
    stats = _build({"c1": [_call(_at(27))]}, staff={"c1"})
    assert stats.rows == [] and stats.excluded_staff_reached == 1


@pytest.mark.parametrize("verdict,counter", [
    (True, "excluded_staff_reached_on_old_calls"), (None, "excluded_staff_unknown"),
])
def test_old_unchecked_staff_calls_are_checked_first(verdict, counter):
    stats = _build({"c1": [_call(_at(27))]}, unjudged={"c1": ["old staff call"]}, rose=lambda t: verdict)
    assert stats.rows == [] and getattr(stats, counter) == 1 and stats.calls_judged == 0


def test_old_staff_voicemail_does_not_exclude():
    assert len(_build({"c1": [_call(_at(27))]}, unjudged={"c1": ["leave a message"]}).rows) == 1


def test_calls_from_sunday_on_are_left_out():
    calls = [_call(back.CUTOFF, cid="c1"), _call(back.CUTOFF - timedelta(minutes=1), cid="c1")]
    per, _ = back.assign_calls(calls, {"c1"}, {})
    assert len(per["c1"]) == 1


def test_phone_match_only_when_the_number_has_one_owner():
    calls = [_call(_at(20), phone="+15550001111"), _call(_at(20), phone="+15550002222"), _call(_at(20), phone="+15550003333")]
    owners = {"5550001111": {"c1"}, "5550002222": {"c1", "other"}, "5550003333": {"not-explorer"}}
    per, shared = back.assign_calls(calls, {"c1"}, owners)
    assert (list(per), len(per["c1"]), shared) == (["c1"], 1, 1)


def _record(**kw):
    base = {"ghl_contact_id": "c1", "last_connected_call_at": "2026-11-27T18:00:00Z",
            "reached": "True", "call_outcome": "reached", "caller": "cora_ai"}
    return {**base, **kw}


def test_the_reviewed_file_is_read_back_exactly():
    assert back.parse_approved_rows([_record()]) == [{**_record(), "reached": True}]


@pytest.mark.parametrize("records", [
    [_record(caller="rose")], [_record(call_outcome="voicemail")], [_record(reached="False")],
    [_record(), _record()], [_record(ghl_contact_id="")], [_record(extra="x")],
    [_record(last_connected_call_at="2026-11-29T18:00:00Z")], [_record(last_connected_call_at="2026-11-27 18:00")],
])
def test_a_changed_file_is_refused(records):
    with pytest.raises(ValueError):
        back.parse_approved_rows(records)


# Made-up lines in the shapes seen on the live review: none of these is a person taking part.
@pytest.mark.parametrize("said", [
    "Hello?", "Hello? Hello?", "Hi.", "Bye.", "Good afternoon.", "Six.", "Hi. If you", "Hi. If you record your --",
    "name and reason for calling. I'll see if this person is available. Thanks. Please stay on the line.",
    "Hi. I'm a call assistant recording this call for the person you're trying to reach.",
    "Hello. You've reached Sam Sample.", "Sam Sample.",
])
def test_screeners_recordings_and_bare_greetings_do_not_count(said):
    assert not back.may_be_live(_call(_at(27), transcript=f"bot: Hi.{chr(10)}human: {said}"))


@pytest.mark.parametrize("said", [
    "Yes. Yes. No.", "Can I call you later?", "Hello? I can't hear you.",
    "If you record your name and reason for calling, I'll see if this person is available. What do you need?",
])
def test_a_short_real_reply_still_counts(said):
    assert back.may_be_live(_call(_at(27), transcript=f"bot: Hi.{chr(10)}human: {said}"))


@pytest.mark.parametrize("last,kept", [
    (None, True), (_at(27), True), (_at(27) - timedelta(days=1), True),
    (_at(27) + timedelta(minutes=2), False), (_at(30), False),
])
def test_a_later_attempt_by_anyone_removes_the_contact(last, kept):
    rows = _build({"c1": [_call(_at(27))]}).rows
    latest = {} if last is None else {"c1": last}
    assert back.drop_superseded(rows, latest) == (rows if kept else [])
