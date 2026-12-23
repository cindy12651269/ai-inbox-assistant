"""Add a user to an org, creating the org if needed. Connects with MIGRATION_DATABASE_URL (the
owner): the app's role cannot write these tables. Safe to run twice.

Usage: python -m app.cli.create_org --org SLUG --user-id UUID [--role owner|reviewer] [--name NAME]
"""

from __future__ import annotations

import argparse
import os
import uuid

from app.db.session import make_engine, make_sessionmaker
from app.services import orgs


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--org", required=True, help="org id: a lowercase slug")
    parser.add_argument("--user-id", required=True, help="the user's UID in Supabase")
    parser.add_argument("--role", choices=orgs.ROLES, default="owner")
    parser.add_argument("--name", default="", help="display name (default: the org id)")
    args = parser.parse_args(argv)
    try:
        user_id = uuid.UUID(args.user_id)
    except ValueError:
        raise SystemExit("error: --user-id must be a UUID") from None
    url = os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("error: MIGRATION_DATABASE_URL (the owner's URL) is not set")
    try:
        engine = make_engine(url)
        with make_sessionmaker(engine)() as session:
            added = orgs.add_member(session, org_id=args.org, name=args.name, user_id=user_id, role=args.role)
    except orgs.Refused as exc:
        raise SystemExit(f"error: {exc}") from None
    except Exception as exc:  # the driver's message can repeat parts of the URL
        raise SystemExit(f"error: nothing was changed ({type(exc).__name__})") from None
    print("member added" if added else "already a member: nothing changed")


if __name__ == "__main__":
    main()
