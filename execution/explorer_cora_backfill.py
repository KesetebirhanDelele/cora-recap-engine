"""
Operator tool for the one-time cora_ai catch-up (spec/49 addendum). Logic: app/services/explorer_cora_backfill.py.

Two steps, so what is sent is exactly what was reviewed (the judge is not run again on send):
  preview (default)  reads GHL tags, call records and transcripts; asks the LLM judge; CSV to stdout, counts to stderr.
                     Sends nothing and writes nothing.
  --send             reads that CSV from stdin, drops any contact Rose/Taiwo have reached since or anyone has tried
                     to call since that call, POSTs the rest.
                     Does not move the daily push's success time.

Run on the server:
  docker compose exec -T worker-quality python -m execution.explorer_cora_backfill > cora.csv
  docker compose exec -T worker-quality python -m execution.explorer_cora_backfill --send < cora.csv

Prints counts and GHL contact ids only: no names, phones, transcripts or tokens.
"""
from __future__ import annotations

import csv
import re
import sys
import time
from datetime import datetime, timezone

from sqlalchemy import func, select, text

from app.adapters.ghl import GHLClient
from app.adapters.openai_client import OpenAIClient
from app.config import get_settings
from app.core.explorer_guard import exclusion_tags
from app.core.human_answer_judge import judge_human_answer, reached_conditions
from app.db import get_sync_session
from app.models.staff_call_quality import StaffCallQuality as S
from app.services import explorer_contact_activity as eca
from app.services import explorer_cora_backfill as back


def all_contacts(ghl: GHLClient) -> list[dict]:
    """Every contact in the location. Fails rather than work from a partial list."""
    seen: dict[str, dict] = {}
    cursor, total = None, None
    while True:
        res = ghl.search_contacts([], page_limit=100, search_after=cursor)
        total = res.get("total", total)
        page = res.get("contacts", [])
        new = [c for c in page if c["id"] not in seen]
        seen.update({c["id"]: c for c in new})
        cursor = page[-1].get("searchAfter") if page else None
        if len(page) < 100 or not cursor or not new:
            break
        time.sleep(0.15)
    if total is None or len(seen) < total * 0.99:
        raise SystemExit(f"GHL contact sweep incomplete: {len(seen)} of {total}")
    return list(seen.values())


def staff_reached_ids(session, reps: tuple[str, ...]) -> set[str]:
    q = select(S.ghl_contact_id).where(*reached_conditions(S), S.rep_user_id.in_(reps)).distinct()
    return {x for (x,) in session.execute(q).all()}


def latest_attempts(session, phone_by_id: dict[str, str]) -> dict[str, datetime]:
    """{contact id: time of the last outbound call anyone tried}: Cora (any campaign, by id or phone) and all staff."""
    cora = text(
        "select max(coalesce(call_started_at,start_time_utc,created_at)) from call_events "
        "where lower(coalesce(direction,''))='outbound' and not report_excluded and (contact_id=:cid or (:phone<>'' and "
        "right(regexp_replace(coalesce(raw_payload_json->>'phone_number_to',''),'[^0-9]','','g'),10)=:phone))")
    out: dict[str, datetime] = {}
    for cid, phone in phone_by_id.items():
        number = re.sub(r"\D", "", phone or "")[-10:]
        times = [
            session.execute(cora, {"cid": cid, "phone": number if len(number) == 10 else ""}).scalar(),
            session.execute(select(func.max(S.call_time)).where(S.ghl_contact_id == cid, S.direction == "outbound")).scalar(),
        ]
        known = [t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in times if t]
        if known:
            out[cid] = max(known)
    return out


def preview(settings) -> int:
    reps = eca.rep_ids(settings)
    wanted = {t.strip().lower() for t in exclusion_tags(settings) if t.strip()}
    if not reps or not wanted:
        raise SystemExit("rep ids or Explorer tags are not configured")
    contacts = all_contacts(GHLClient(settings=settings))
    explorers = {c["id"] for c in contacts if wanted & {str(t).strip().lower() for t in (c.get("tags") or [])}}
    ids_by_phone: dict[str, set[str]] = {}
    for c in contacts:
        number = re.sub(r"\D", "", str(c.get("phone") or ""))[-10:]
        if len(number) == 10:
            ids_by_phone.setdefault(number, set()).add(c["id"])
    client = OpenAIClient(settings=settings)
    model = getattr(settings, "openai_model_human_answer", None) or "gpt-4o-mini"
    with get_sync_session() as session:
        session.execute(text("set transaction read only"))
        found = session.execute(text(
            "select contact_id, raw_payload_json->>'phone_number_to', "
            "coalesce(call_started_at,start_time_utc,created_at), end_call_reason, status, transcript from call_events "
            "where lower(coalesce(direction,''))='outbound' and campaign_name in ('New Lead','Cold Lead') "
            "and coalesce(call_started_at,start_time_utc,created_at) < :cutoff and not report_excluded"
        ), {"cutoff": back.CUTOFF}).all()
        per, shared = back.assign_calls((back.CoraCall(*r) for r in found), explorers, ids_by_phone)
        reached = staff_reached_ids(session, reps)
        unjudged: dict[str, list[str]] = {}
        q = select(S.ghl_contact_id, S.transcript_text).where(
            S.rep_user_id.in_(reps), S.direction == "outbound", S.call_connected.is_(True),
            S.answered_by_human.is_(None), S.ghl_contact_id.in_(list(per)))
        for cid, transcript in session.execute(q).all():
            unjudged.setdefault(cid, []).append(transcript)
        stats = back.build_cora_rows(
            per, reached, unjudged,
            judge_cora=lambda t: judge_human_answer(t, client, model, prompt=back.CORA_PROMPT),
            judge_staff=lambda t: judge_human_answer(t, client, model),
        )
        phone_by_id = {c["id"]: c.get("phone") or "" for c in contacts}
        final = back.drop_superseded(
            stats.rows, latest_attempts(session, {r["ghl_contact_id"]: phone_by_id.get(r["ghl_contact_id"], "") for r in stats.rows}))
    writer = csv.DictWriter(sys.stdout, back.COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(final)
    print(f"# PREVIEW explorers_tagged={len(explorers)} explorers_cora_called={stats.explorers_called} "
          f"excluded_staff_reached={stats.excluded_staff_reached} candidates={stats.candidates} "
          f"excluded_staff_reached_on_old_calls={stats.excluded_staff_reached_on_old_calls} "
          f"excluded_staff_unknown={stats.excluded_staff_unknown} cora_calls_judged={stats.calls_judged} "
          f"judge_failures={stats.judge_failures} calls_skipped_shared_phone={shared} "
          f"excluded_later_attempt={len(stats.rows) - len(final)} rows={len(final)}",
          file=sys.stderr)
    return 0


def send(settings) -> int:
    rows = back.parse_approved_rows(csv.DictReader(sys.stdin.read().splitlines()))
    ghl = GHLClient(settings=settings)
    phone_by_id = {}
    for row in rows:  # a failed lookup stops the send: we could miss a later attempt
        contact = ghl.get_contact(row["ghl_contact_id"])
        phone_by_id[row["ghl_contact_id"]] = contact.get("contact", contact).get("phone") or ""
        time.sleep(0.15)
    with get_sync_session() as session:
        reached = staff_reached_ids(session, eca.rep_ids(settings))
        latest = latest_attempts(session, phone_by_id)
    unreached = [r for r in rows if r["ghl_contact_id"] not in reached]
    keep = back.drop_superseded(unreached, latest)
    client = eca.ContactActivityClient(
        getattr(settings, "explorer_contact_activity_url", "") or "", getattr(settings, "cora_service_token", "") or "")
    totals = dict.fromkeys(("received", "matched", "unmatched", "written", "unchanged", "rejected_future"), 0)
    for i in range(0, len(keep), eca.BATCH_SIZE):
        data = client.post(keep[i:i + eca.BATCH_SIZE])
        for key in totals:
            totals[key] += int(data.get(key) or 0)
        if data.get("unmatched_ghl_contact_ids"):
            print("# UNMATCHED " + " ".join(map(str, data["unmatched_ghl_contact_ids"])), file=sys.stderr)
    print(f"# SENT rows={len(keep)} dropped_staff_reached_since_preview={len(rows) - len(unreached)} "
          f"dropped_later_attempt={len(unreached) - len(keep)} "
          + " ".join(f"{k}={v}" for k, v in totals.items()), file=sys.stderr)
    return 0


def main(argv: list[str]) -> int:
    settings = get_settings()
    return send(settings) if "--send" in argv else preview(settings)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
