"""Fetch new Gmail messages into the database, then triage them.

Usage: python -m app.cli.fetch [--days N] [--org ORG_ID] [--no-triage]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from app.cli.triage import deps_or_exit, summary
from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.llm.factory import describe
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
    # Built before fetching, so a bad LLM setting fails before anything is stored.
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    deps = None if args.no_triage else deps_or_exit(settings, factory)
    provider = GmailProvider.from_token(settings)
    since = datetime.now(UTC) - timedelta(days=args.days)
    with factory() as session:
        bind_org(session, org_id)
        result = fetch_and_store(session, provider, org_id=org_id, since=since)
        print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")
        print(f"documents={result.documents_stored} (run `python -m app.cli.extract` to read them)")
        if deps is not None:
            print(describe(deps.llm, settings))
            print(summary(triage_new(session, deps, org_id=org_id)))


if __name__ == "__main__":
    main()
