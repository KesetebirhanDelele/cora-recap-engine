"""One content-check decision per message (spec/35). Regression: 2026-12-10 three copies of a staff "AI Call Recap" email
were cleared 2-0 by the judge at 23:25, re-judged on later passes (the judge's cache is in memory only), split 1-1 and each
raised a ghl_content_flag alert. No real DB (an in-memory SQLite table stands in for channel_events), no real LLM."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.services import content_judge as cj
from app.services import delivery_sync as ds

NOW = datetime(2026, 12, 10, 23, 39, tzinfo=timezone.utc)
RECAP = ("AI Receptionist: The program is designed to help learners build strong AI skills, "
         "but we don't guarantee jobs or placements.")


@pytest.fixture(autouse=True)
def _clear_cache():
    cj._cache.clear()
    yield
    cj._cache.clear()


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE channel_events (kind TEXT, channel TEXT, external_id TEXT, error TEXT)"))
    with Session(engine) as s:
        yield s


def _add(session, kind, external_id="m1", channel="email", error=None):
    session.execute(text("INSERT INTO channel_events VALUES (:k, :ch, :x, :e)"),
                    {"k": kind, "ch": channel, "x": external_id, "e": error})


def _run(session, body=RECAP, mid="m1", channel="email", verdict=cj.UNCLEAR):
    """Run _flag_content with the judge and the event writer stubbed. Returns (events_written, judge_calls)."""
    events, calls = [], []

    def fake_judge(settings, message_id, text_, prior, terms=None):
        calls.append(message_id)
        return verdict

    with patch.object(ds, "_upsert_event", lambda *a, **kw: events.append(kw)), \
            patch.object(ds, "_contact_email", lambda settings, cid: "lead@example.com"), \
            patch("app.services.content_judge.judge", fake_judge), \
            patch("app.core.app_config.get_config_value", lambda key, s, st, default=None: default):
        ds._flag_content(session, SimpleNamespace(), {"id": mid, "body": body, "source": "app"}, channel, "c1", NOW, NOW)
    return events, calls


# ── the query itself ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["content_ok", "content_flag", ds.INTERNAL_KIND])
def test_a_recorded_outcome_counts_as_decided(session, kind):
    _add(session, kind)
    assert ds._already_decided(session, "email", "m1") is True


@pytest.mark.parametrize("kind", ["delivery", "staff_seen", "reply"])
def test_other_rows_for_the_message_do_not_count(session, kind):
    """A delivery status, or staff_seen (an employment hit still goes on to the judge), is not a content decision."""
    _add(session, kind)
    assert ds._already_decided(session, "email", "m1") is False


def test_an_opt_out_answer_flag_is_a_different_check(session):
    _add(session, "content_flag", channel="sms", error="answered_opt_out")
    assert ds._already_decided(session, "sms", "m1") is False


def test_decision_is_per_message_and_channel(session):
    _add(session, "content_ok", external_id="other")
    _add(session, "content_ok", channel="sms")
    assert ds._already_decided(session, "email", "m1") is False


def test_no_session_or_unreadable_table_means_check_again():
    assert ds._already_decided(None, "email", "m1") is False
    broken = Session(create_engine("sqlite://"))          # no channel_events table: the read fails
    assert ds._already_decided(broken, "email", "m1") is False


# ── wiring: _flag_content ────────────────────────────────────────────────────

def test_regression_cleared_recap_is_not_judged_again_or_flagged(session):
    _add(session, "content_ok")
    events, calls = _run(session, verdict=cj.UNCLEAR)
    assert calls == [] and events == []


def test_already_flagged_message_is_not_judged_again(session):
    _add(session, "content_flag", error="placement, jobs")
    events, calls = _run(session, verdict=cj.NOT_OFFERING)
    assert calls == [] and events == []


def test_first_pass_still_judges_and_flags_an_unclear_message(session):
    events, calls = _run(session, verdict=cj.UNCLEAR)
    assert calls == ["m1"]
    assert [e["kind"] for e in events] == ["content_flag"]


def test_first_pass_still_clears_a_denial(session):
    events, calls = _run(session, verdict=cj.NOT_OFFERING)
    assert calls == ["m1"] and [e["kind"] for e in events] == ["content_ok"]


def test_message_with_no_forbidden_word_never_reads_the_table(session):
    with patch.object(ds, "_already_decided", side_effect=AssertionError("should not be called")):
        events, calls = _run(session, body="Thanks for your call today, see you Thursday.")
    assert events == [] and calls == []
