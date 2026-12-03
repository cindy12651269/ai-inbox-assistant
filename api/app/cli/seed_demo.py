"""Load the synthetic demo inbox through the same ingestion path as real mail.

Usage: python -m app.cli.seed_demo [--org ORG_ID]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.mail.fake import FakeMailProvider
from app.services.ingest import fetch_and_store


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        result = fetch_and_store(
            session,
            FakeMailProvider(),
            org_id=args.org or settings.default_org_id,
            since=datetime(1970, 1, 1, tzinfo=UTC),
            actor="seed_demo",
        )
    print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")


if __name__ == "__main__":
    main()
