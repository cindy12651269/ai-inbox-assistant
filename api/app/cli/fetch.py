"""Fetch new Gmail messages into the database, then triage them.

Usage: python -m app.cli.fetch [--days N] [--org ORG_ID] [--no-triage]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from app.cli.triage import summary
from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.flow.defaults import default_deps
from app.mail.gmail import GmailProvider
from app.services.ingest import fetch_and_store
from app.services.triage import triage_new


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="fetch messages from the last N days")
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--no-triage", action="store_true", help="store only; skip the triage flow")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    provider = GmailProvider.from_token(settings)
    since = datetime.now(UTC) - timedelta(days=args.days)
    with factory() as session:
        result = fetch_and_store(session, provider, org_id=org_id, since=since)
        print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")
        if not args.no_triage:
            print(summary(triage_new(session, default_deps(), org_id=org_id)))


if __name__ == "__main__":
    main()
