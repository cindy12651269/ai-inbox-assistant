"""Fetch new Gmail messages into the database.

Usage: python -m app.cli.fetch [--days N] [--org ORG_ID]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.mail.gmail import GmailProvider
from app.services.ingest import fetch_and_store


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="fetch messages from the last N days")
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    provider = GmailProvider.from_token(settings)
    since = datetime.now(UTC) - timedelta(days=args.days)
    with factory() as session:
        result = fetch_and_store(session, provider, org_id=args.org or settings.default_org_id, since=since)
    print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")


if __name__ == "__main__":
    main()
