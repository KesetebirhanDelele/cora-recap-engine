"""
Backfill GHL call status, the AI-agent marker and staff comments onto calls already stored (spec/59). Read-only on GHL.

  python -m execution.backfill_call_outcomes --since 2026-11-01            # dry run: counts only, writes nothing
  python -m execution.backfill_call_outcomes --since 2026-11-01 --apply

Run inside a worker container. Safe to rerun: it only sets values that differ. One GHL read per conversation.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timezone

from sqlalchemy import text


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--since", required=True, type=date.fromisoformat)
    p.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    p.add_argument("--pause", type=float, default=0.15, help="seconds between GHL reads")
    args = p.parse_args(argv)

    from app.adapters.ghl import GHLClient
    from app.config import get_settings
    from app.db import get_sync_session
    from app.services.admissions_report import apply_conversation

    settings = get_settings()
    since = datetime.combine(args.since, datetime.min.time(), timezone.utc)
    totals = {"conversations": 0, "status": 0, "comments": 0, "errors": 0}
    with get_sync_session() as session, GHLClient(settings=settings,
                                                  api_key_override=settings.ghl_conversations_api_key) as cc:
        conv_ids = [r[0] for r in session.execute(text(
            "SELECT DISTINCT ghl_conversation_id FROM staff_call_quality WHERE call_time >= :s "
            "AND ghl_conversation_id IS NOT NULL"), {"s": since})]
        print(f"{len(conv_ids)} conversations with calls since {args.since}")
        for i, cid in enumerate(conv_ids, 1):
            try:
                n = apply_conversation(session, cid, cc.get_conversation_messages(cid, limit=100))
                if args.apply:
                    session.commit()
                else:
                    session.rollback()
                totals["status"] += n["status"]
                totals["comments"] += n["comments"]
            except Exception as exc:  # noqa: BLE001 - one bad conversation must not stop the run
                session.rollback()
                totals["errors"] += 1
                print(f"  conversation {i}: {type(exc).__name__}")
            totals["conversations"] += 1
            if i % 200 == 0:
                print(f"  {i}/{len(conv_ids)} ... {totals}")
            time.sleep(args.pause)
    print(("APPLIED " if args.apply else "DRY RUN ") + str(totals))
    return 0


if __name__ == "__main__":
    sys.exit(main())
