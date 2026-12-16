"""
Manage who may sign in to the dashboard (spec/58). The same list is editable in Settings > Dashboard access; this
command exists to add the first operator and for recovery.

  python -m execution.dashboard_users add --email person@example.com --name "Taiwo" --role viewer
  python -m execution.dashboard_users list
  python -m execution.dashboard_users remove --email person@example.com

Run on the server inside the dashboard-api container. People sign in with a link emailed to the address on the list;
no password or key is ever shown here. Removing a person signs them out everywhere at once.
"""
from __future__ import annotations

import argparse
import sys

from app.api import access
from app.services import dashboard_access as svc

BY = "server-cli"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--email", required=True)
    a.add_argument("--name", required=True)
    a.add_argument("--role", required=True, choices=access.ROLES)
    r = sub.add_parser("remove")
    r.add_argument("--email", required=True)
    sub.add_parser("list")
    args = p.parse_args(argv)

    from app.db import get_sync_session

    with get_sync_session() as session:
        if args.cmd == "add":
            try:
                u = svc.add_user(session, args.email, args.name, args.role, by=BY)
            except ValueError as exc:
                print(f"Not added: {exc}")
                return 1
            session.commit()
            print(f"Added {u['name']} ({u['email']}) as {u['role']}. They can now sign in with an emailed link.")
        elif args.cmd == "remove":
            ok = svc.remove_by_email(session, args.email, by=BY)
            session.commit()
            print("Removed; signed out everywhere." if ok else "No active person with that email.")
            return 0 if ok else 1
        else:
            for u in svc.list_users(session):
                state = "active" if u["active"] else f"removed {u['removed_at']:%Y-%m-%d}"
                seen = f"{u['last_seen_at']:%Y-%m-%d %H:%M}" if u["last_seen_at"] else "never"
                print(f"{u['name']:<20} {u['email']:<36} {u['role']:<9} {state:<18} last seen {seen}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
