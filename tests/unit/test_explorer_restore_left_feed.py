"""plan_one: who goes back on Rose's list after the 2026-12-09 empty-link feed (pure logic, no I/O)."""
from datetime import datetime, timedelta, timezone

from app.services import explorer_queue_logic as L
from app.services.explorer_queue_feed import FeedRow
from execution.explorer_restore_left_feed import plan_one

T0 = datetime(2026, 11, 21, tzinfo=timezone.utc)
BASE_TAGS = frozenset({L.TAG_PRIORITY, L.TAG_SOURCE, "ent-score-mid", L.TAG_OUT_LEFT_QUEUE})


def row(score=30.0):
    return FeedRow(enrollment_id="e1", name=None, ghl_url=None, primary_state="NOT_STARTED", score=score,
                   reasons=("why",))


def plan(**kw):
    args = dict(contact_id="c1", location_id="loc", tagged_at=T0, last_score=30.0, last_summary_hash=None,
                feed_row=row(), current_tags=BASE_TAGS, ai_campaign=False, last_connected=None, stage_map={})
    args.update(kw)
    return plan_one(**args)


def test_restore_removes_left_queue_tag_and_updates_score_band():
    action, why, d = plan(feed_row=row(score=45.0))
    assert action == "restore" and why == ""
    assert L.TAG_OUT_LEFT_QUEUE in d.tags_to_remove
    assert "ent-score-high" in d.tags_to_add and "ent-score-mid" in d.tags_to_remove
    assert d.write_score == 45.0


def test_restore_same_score_still_removes_exit_tag():
    action, _, d = plan()
    assert action == "restore"
    assert d.tags_to_remove == frozenset({L.TAG_OUT_LEFT_QUEUE})
    assert d.write_score is None


def test_hold_when_not_in_feed():
    assert plan(feed_row=None)[:2] == ("hold", "not in today's feed")


def test_hold_on_ai_campaign():
    assert plan(ai_campaign=True)[0] == "hold"


def test_hold_on_rose_outcome_and_connected_tags():
    assert plan(current_tags=BASE_TAGS | {"ent-out-enrolled"})[1] == "has ent-out-enrolled"
    assert plan(current_tags=BASE_TAGS | {L.TAG_OUT_CONNECTED})[1] == "has ent-out-connected-call"


def test_hold_on_connected_call_after_tagging():
    action, why, _ = plan(last_connected=T0 + timedelta(days=3))
    assert action == "hold" and why == "would exit: connected_call"


def test_old_connected_call_before_tagging_does_not_hold():
    assert plan(last_connected=T0 - timedelta(days=3))[0] == "restore"


def test_hold_when_exit_tag_already_removed_by_hand():
    assert plan(current_tags=BASE_TAGS - {L.TAG_OUT_LEFT_QUEUE})[0] == "hold"
