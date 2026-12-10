"""
One-off: put back on Rose's list the people wrongly taken off on 2026-12-09 (spec 49 addendum).

On 2026-12-09 Ali's feed arrived with every ghl_url empty, so the nightly run matched nobody and tagged all 47
open contacts ent-out-left-queue (exit_reason left_feed). The feed still carries enrollment_id, which we stored
for each contact, so we can tell who is genuinely still in the feed without the GHL link.

Two steps, so what is applied is exactly what was reviewed:
  preview (default)  reads the live feed, our ledger, GHL tags and call records. Writes a CSV to stdout, counts to
                     stderr. Changes nothing in GHL or the database.
  --apply            reads that CSV from stdin. For each "restore" row: re-reads the contact and re-checks every
                     hold rule, then removes ent-out-left-queue, writes today's score / band / stage / why-now, clears
                     drained_at and exit_reason, writes an audit row, and reads the tags back.

Run on the server:
  docker compose exec -T worker-quality python -m execution.explorer_restore_left_feed > restore.csv
  docker compose exec -T worker-quality python -m execution.explorer_restore_left_feed --apply < restore.csv

Prints GHL contact ids, enrollment ids and scores only: no names, phones or tokens.
"""
from __future__ import annotations

import csv
import dataclasses
import sys
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import func, select

from app.config import get_settings
from app.core.human_answer_judge import reached_conditions
from app.services import explorer_queue_logic as L
from app.services.explorer_queue import _apply_decision, _load_stage_map, _read_contact
from app.services.explorer_queue_feed import FeedRow

DRAIN_DAY = date(2026, 12, 9)
AUDIT_ACTION = "explorer_left_feed_restore"
FIELDS = ["contact_id", "enrollment_id", "action", "hold_reason", "old_score", "new_score",
          "tags_to_add", "tags_to_remove", "writes_summary"]


def plan_one(
    *,
    contact_id: str,
    location_id: str,
    tagged_at: datetime,
    last_score: float | None,
    last_summary_hash: str | None,
    feed_row: FeedRow | None,
    current_tags: frozenset[str],
    ai_campaign: bool,
    last_connected: datetime | None,
    stage_map: dict[str, str],
) -> tuple[str, str, L.Decision | None]:
    """Return ("restore" | "hold", reason, reconcile decision). Pure: no I/O.

    Hold (stay off the list) when: not in today's feed; AI Campaign = Yes; Rose's outcome tag or the
    connected-call tag is on the contact; a connected call happened after we first tagged them; the queue tag
    is gone; or the left-queue tag is already gone (someone changed it by hand: leave it alone).
    """
    if feed_row is None:
        return "hold", "not in today's feed", None
    if ai_campaign:
        return "hold", "AI Campaign = Yes", None
    if L.TAG_PRIORITY not in current_tags:
        return "hold", "ent-priority-call missing", None
    if L.TAG_OUT_LEFT_QUEUE not in current_tags:
        return "hold", "ent-out-left-queue already removed", None
    if L.TAG_OUT_CONNECTED in current_tags:
        return "hold", "has ent-out-connected-call", None
    for tag in L.OUT_TERMINAL_TAGS:
        if tag in current_tags:
            return "hold", f"has {tag}", None
    state = L.ContactState(tagged_at=tagged_at, drained_at=None, exit_reason=None,
                           last_score=last_score, last_summary_hash=last_summary_hash)
    row = dataclasses.replace(
        feed_row, ghl_url=f"https://app.gohighlevel.com/v2/location/{location_id}/contacts/detail/{contact_id}")
    d = L.decide_row(row, allowed_location_id=location_id, ai_campaign=False,
                     current_tags=current_tags - {L.TAG_OUT_LEFT_QUEUE}, state=state,
                     last_connected_call_time=last_connected, stage_map=stage_map)
    if d.action == L.EXIT:
        return "hold", f"would exit: {d.exit_reason}", None
    if d.action not in (L.RECONCILE, L.ALREADY):
        return "hold", f"unexpected decision {d.action}", None
    return "restore", "", dataclasses.replace(d, tags_to_remove=d.tags_to_remove | {L.TAG_OUT_LEFT_QUEUE})


def _load(session, settings, client):
    from app.models.explorer_queue import ExplorerQueueContact as C
    from app.models.staff_call_quality import StaffCallQuality as S
    from app.services.explorer_queue_feed import build_feed

    result = build_feed(settings).fetch(view="reach_out", limit=settings.explorer_queue_batch_cap)
    if not result.complete:
        raise SystemExit("feed read incomplete; not safe to decide who is still in it")
    feed = {r.enrollment_id: r for r in result.rows if r.enrollment_id}
    people = [c for c in session.execute(select(C).where(C.exit_reason == L.REASON_LEFT_FEED)).scalars()
              if c.drained_at and c.drained_at.astimezone(timezone.utc).date() == DRAIN_DAY]
    ids = [c.ghl_contact_id for c in people]
    last_connected = dict(session.execute(
        select(S.ghl_contact_id, func.max(S.call_time))
        .where(S.ghl_contact_id.in_(ids), *reached_conditions(S)).group_by(S.ghl_contact_id)).all()) if ids else {}
    return feed, people, last_connected


def _plan(c, feed, last_connected, settings, client, stage_map):
    tags, ai = _read_contact(client.get_contact(c.ghl_contact_id), settings.explorer_queue_ai_campaign_field_id)
    row = feed.get(c.enrollment_id)
    action, why, d = plan_one(
        contact_id=c.ghl_contact_id, location_id=c.ghl_location_id, tagged_at=c.tagged_at,
        last_score=c.last_score, last_summary_hash=c.last_summary_hash, feed_row=row, current_tags=tags,
        ai_campaign=ai, last_connected=last_connected.get(c.ghl_contact_id), stage_map=stage_map)
    return row, action, why, d


def preview() -> None:
    from app.adapters.ghl import GHLClient
    from app.db import get_sync_session

    settings = get_settings()
    client = GHLClient(settings=settings)
    stage_map = _load_stage_map(settings)
    w = csv.DictWriter(sys.stdout, fieldnames=FIELDS)
    w.writeheader()
    counts: dict[str, int] = {}
    with get_sync_session() as session:
        feed, people, last_connected = _load(session, settings, client)
        for c in sorted(people, key=lambda x: x.ghl_contact_id):
            row, action, why, d = _plan(c, feed, last_connected, settings, client, stage_map)
            counts[why or action] = counts.get(why or action, 0) + 1
            w.writerow({
                "contact_id": c.ghl_contact_id, "enrollment_id": c.enrollment_id, "action": action,
                "hold_reason": why, "old_score": c.last_score, "new_score": row.score if row else "",
                "tags_to_add": " ".join(sorted(d.tags_to_add)) if d else "",
                "tags_to_remove": " ".join(sorted(d.tags_to_remove)) if d else "",
                "writes_summary": bool(d and d.write_summary),
            })
        session.rollback()  # preview never writes
    print(f"people drained left_feed on {DRAIN_DAY}: {len(people)}", file=sys.stderr)
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}", file=sys.stderr)


def apply() -> None:
    from app.adapters.ghl import GHLClient
    from app.core.mode_flags import get_mode_flags
    from app.db import get_sync_session
    from app.models.audit import AuditLog

    approved = {r["contact_id"] for r in csv.DictReader(sys.stdin) if r["action"] == "restore"}
    settings = get_settings()
    client = GHLClient(settings=settings)
    stage_map = _load_stage_map(settings)
    done, held, failed = 0, 0, 0
    with get_sync_session() as session:
        flags = get_mode_flags(session, settings)
        if not flags.ghl_writes_enabled:
            raise SystemExit("ghl_writes_enabled is off; nothing written")
        feed, people, last_connected = _load(session, settings, client)
        for c in [p for p in people if p.ghl_contact_id in approved]:
            row, action, why, d = _plan(c, feed, last_connected, settings, client, stage_map)
            if action != "restore" or d is None:
                held += 1
                print(f"HELD {c.ghl_contact_id}: {why}", file=sys.stderr)
                continue
            try:
                _apply_decision(client, d, settings, flags)
                back, _ = _read_contact(client.get_contact(c.ghl_contact_id), settings.explorer_queue_ai_campaign_field_id)
                if L.TAG_OUT_LEFT_QUEUE in back or L.TAG_PRIORITY not in back:
                    raise RuntimeError("read-back: left-queue tag still present or queue tag missing")
            except Exception as exc:
                failed += 1
                print(f"FAILED {c.ghl_contact_id}: {exc}", file=sys.stderr)
                continue
            now = datetime.now(timezone.utc)
            old = {"drained_at": c.drained_at.isoformat(), "exit_reason": c.exit_reason, "last_score": c.last_score}
            c.drained_at, c.exit_reason, c.callback_hold = None, None, d.callback_hold
            if d.write_score is not None:
                c.last_score = row.score
            if d.write_summary is not None:
                c.last_summary_hash = L.summary_hash(d.write_summary)
            c.last_stage_tag = next((t for t in d.tags_to_add if t in L.STAGE_TAGS), c.last_stage_tag)
            c.last_score_band_tag = next((t for t in d.tags_to_add if t in L.BAND_TAGS), c.last_score_band_tag)
            c.updated_at = now
            session.add(AuditLog(
                id=str(uuid.uuid4()), entity_type="explorer_queue_contact", entity_id=c.ghl_contact_id,
                action=AUDIT_ACTION, operator_id="kes (one-off script)",
                context_json={"before": old, "enrollment_id": c.enrollment_id, "new_score": row.score,
                              "tags_added": sorted(d.tags_to_add), "tags_removed": sorted(d.tags_to_remove)}))
            session.commit()
            done += 1
    print(f"approved {len(approved)} | restored {done} | held on re-check {held} | failed {failed}", file=sys.stderr)


if __name__ == "__main__":
    apply() if "--apply" in sys.argv[1:] else preview()
