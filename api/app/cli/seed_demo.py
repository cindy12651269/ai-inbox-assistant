"""Load the synthetic demo inbox through the same ingestion path as real mail, then triage it.

Usage: python -m app.cli.seed_demo [--org ORG_ID] [--no-triage]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from app.cli.triage import summary
from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.flow.defaults import default_deps
from app.llm.factory import describe
from app.mail.fake import FakeMailProvider
from app.services.ingest import fetch_and_store
from app.services.triage import triage_new


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--no-triage", action="store_true", help="store only; skip the triage flow")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    # Built before fetching, so a bad LLM setting fails before anything is stored.
    deps = None if args.no_triage else default_deps(settings)
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        result = fetch_and_store(
            session,
            FakeMailProvider(),
            org_id=org_id,
            since=datetime(1970, 1, 1, tzinfo=UTC),
            actor="seed_demo",
        )
        print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")
        if deps is not None:
            print(describe(deps.llm))
            print(summary(triage_new(session, deps, org_id=org_id)))


if __name__ == "__main__":
    main()
