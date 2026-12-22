"""
Read every Explorer call since 2026-07-01 that has not been read with the current prompt version (spec/60).
Read-only on GHL. Writes only to explorer_call_insights. Sends nothing to anyone.

  python -m execution.backfill_explorer_insights                 # dry run: counts only, no AI calls, writes nothing
  python -m execution.backfill_explorer_insights --apply         # read the calls (gpt-4o, about $0.01 a call)
  python -m execution.backfill_explorer_insights --apply --batch 100 --max-batches 3

Run inside a worker container. Safe to rerun and to stop part-way: each call is stored as soon as it is read, and calls
already read are skipped. Works whether or not the daily job flag (explorer_insights_enabled) is on.
"""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true", help="read and store (default: dry run)")
    p.add_argument("--batch", type=int, default=200, help="calls per batch")
    p.add_argument("--max-batches", type=int, default=50)
    args = p.parse_args(argv)

    from app.config import get_settings
    from app.db import get_sync_session
    from app.services.explorer_insights import explorer_contacts, run_insights_cycle

    settings = get_settings()
    with get_sync_session() as session:
        contacts = explorer_contacts(session, settings, use_cache=False)
        print(f"{len(contacts)} Explorers in GHL")
        if not args.apply:
            print("DRY RUN " + str(run_insights_cycle(session, settings, dry_run=True, cap=100000, contacts=contacts)))
            return 0
        total = {"calls": 0, "settled_by_rules": 0, "sent_to_ai": 0, "conversations": 0, "errors": 0}
        for i in range(args.max_batches):
            c = run_insights_cycle(session, settings, cap=args.batch, contacts=contacts, force=True)
            for k in total:
                total[k] += c.get(k, 0)
            print(f"  batch {i + 1}: {c}")
            if c["calls"] < args.batch or c["calls"] == c["errors"]:
                break
    print("APPLIED " + str(total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
