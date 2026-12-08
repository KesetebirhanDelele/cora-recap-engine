"""Spec/49 dashboard tile data — counts and the 'called at least once' list."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base
from app.models.explorer_queue import ExplorerQueueContact, ExplorerQueueRun, ExplorerQueueSkip
from app.models.staff_call_quality import StaffCallQuality
from app.services.dashboard_metrics import get_explorer_queue_summary

T0 = datetime(2026, 11, 4, 12, 0)


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        ExplorerQueueRun.__table__, ExplorerQueueContact.__table__, ExplorerQueueSkip.__table__, StaffCallQuality.__table__])
    return sessionmaker(bind=engine)()


def _contact(s, cid, score, drained=False, reason="connected_call", hold=False):
    s.add(ExplorerQueueContact(ghl_contact_id=cid, ghl_location_id="L", tagged_at=T0, last_score=score,
                               drained_at=T0 + timedelta(days=1) if drained else None,
                               exit_reason=reason if drained else None, callback_hold=hold))


def _call(s, cid, when, connected=False):
    s.add(StaffCallQuality(id=str(uuid.uuid4()), ghl_message_id=str(uuid.uuid4()), ghl_contact_id=cid,
                           call_time=when, call_connected=connected, direction="outbound", answered_by_human=connected))


def test_empty_tables_return_zeros():
    out = get_explorer_queue_summary(_session())
    assert out["queue"] == {"in_queue": 0, "never_called": 0, "called_not_reached": 0,
                            "callback_pending": 0, "exited": 0}
    assert out["exits"] == {}
    assert out["attempted"] == [] and out["runs"] == []


def test_counts_and_attempted_list():
    s = _session()
    _contact(s, "never", 50)
    _contact(s, "tried_twice", 30)
    _contact(s, "tried_once", 60)
    _contact(s, "done", 40, drained=True)
    _contact(s, "no", 10, drained=True, reason="not_interested")
    _contact(s, "cb", 20, hold=True)
    _call(s, "tried_twice", T0 + timedelta(hours=1))
    _call(s, "tried_twice", T0 + timedelta(hours=2))
    _call(s, "tried_once", T0 + timedelta(hours=3))
    _call(s, "never", T0 - timedelta(days=3))          # before the tag: does not count
    _call(s, "done", T0 + timedelta(hours=1), True)
    s.commit()
    out = get_explorer_queue_summary(s)
    assert out["queue"] == {"in_queue": 4, "never_called": 2, "called_not_reached": 2,
                            "callback_pending": 1, "exited": 2}
    assert out["exits"] == {"connected_call": 1, "not_interested": 1}
    assert [(a["ghl_contact_id"], a["attempts"]) for a in out["attempted"]] == [("tried_twice", 2), ("tried_once", 1)]


# ── Report (Kes 2026-12-08): week numbers, who is waiting, exits, trend, not added ──────────────────────────────────
from datetime import timezone  # noqa: E402

from app.services.dashboard_metrics import get_explorer_queue_report  # noqa: E402

NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)      # Tue 12:00 Central


def _listed(s, cid, tagged, drained=None, reason=None, hold=False, stage="ent-stage-doing-work", band="ent-score-low"):
    s.add(ExplorerQueueContact(ghl_contact_id=cid, ghl_location_id="L", tagged_at=tagged, drained_at=drained,
                               exit_reason=reason, callback_hold=hold, last_stage_tag=stage, last_score_band_tag=band))


def test_report_empty_tables_give_zeros():
    out = get_explorer_queue_report(_session(), now=NOW)
    assert out["week"] == {"on_list": 0, "added": 0, "left": 0, "staff_calls": 0, "reached": 0}
    assert out["all_time"] == {"ever_listed": 0, "left": 0, "first_listed": None}
    assert out["waiting"]["never_called"] == 0 and out["exits"] == {"week": {}, "all_time": {}}
    assert len(out["trend"]) == 14 and all(d["on_list"] == 0 for d in out["trend"])
    assert out["not_added"] is None


def test_report_counts():
    s = _session()
    _listed(s, "new_never", NOW - timedelta(days=2))                                  # under 7 days, never called
    _listed(s, "old_never", NOW - timedelta(days=20), stage="ent-stage-not-started", band="ent-score-high")
    _listed(s, "old_tried", NOW - timedelta(days=10), hold=True)                     # called, not reached
    _listed(s, "left_wk", NOW - timedelta(days=12), drained=NOW - timedelta(days=1), reason="left_feed")
    _listed(s, "reached_wk", NOW - timedelta(days=9), drained=NOW - timedelta(days=3), reason="connected_call")
    _listed(s, "left_old", NOW - timedelta(days=30), drained=NOW - timedelta(days=20), reason="not_interested")
    _call(s, "old_tried", NOW - timedelta(days=4))                                   # this week, while listed
    _call(s, "old_tried", NOW - timedelta(days=9))                                   # while listed, before the week
    _call(s, "old_never", NOW - timedelta(days=25))                                  # before listed: not counted
    _call(s, "reached_wk", NOW - timedelta(days=3, minutes=5), connected=True)       # reached this week
    _call(s, "left_old", NOW - timedelta(days=2))                                    # after leaving: not counted
    s.add(ExplorerQueueRun(id="r1", started_at=NOW - timedelta(hours=5), status="completed", dry_run=False,
                           rows_fetched=103, skipped_ai_campaign=23, skipped_no_ghl_url=20, skipped_no_access=9,
                           contacts_failed=0))
    s.commit()
    out = get_explorer_queue_report(s, now=NOW)
    assert out["week"] == {"on_list": 3, "added": 1, "left": 2, "staff_calls": 2, "reached": 1}
    assert out["all_time"]["ever_listed"] == 6 and out["all_time"]["left"] == 3
    w = out["waiting"]
    assert w["never_called"] == 2 and w["callback_hold"] == 1
    assert w["by_age"]["under_7d"] == {"on_list": 1, "never_called": 1}
    assert w["by_age"]["7_14d"] == {"on_list": 1, "never_called": 0}
    assert w["by_age"]["14_28d"] == {"on_list": 1, "never_called": 1}
    assert w["by_stage"] == {"doing-work": 2, "not-started": 1} and w["by_band"] == {"low": 2, "high": 1}
    assert out["exits"]["week"] == {"left_feed": 1, "connected_call": 1}
    assert out["exits"]["all_time"] == {"left_feed": 1, "connected_call": 1, "not_interested": 1}
    assert out["trend"][-1]["day"] == "2026-12-08" and out["trend"][-1]["on_list"] == 3
    by_day = {d["day"]: d for d in out["trend"]}
    assert by_day["2026-12-07"]["left"] == 1 and by_day["2026-12-06"]["added"] == 1
    assert out["not_added"]["in_ranking"] == 103 and out["not_added"]["ai_campaign_yes"] == 23
    assert out["not_added"]["no_ghl_contact"] == 20 and out["not_added"]["other_subaccount"] == 9
