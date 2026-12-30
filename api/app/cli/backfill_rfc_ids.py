"""Fill the Message-ID header of demo messages stored before migration 0004 (follow-up #66).

Replies to those messages thread by `threadId` only until this has run. It only fills a missing
value from the synthetic demo fixtures: it never overwrites one, never deletes, and a second run
changes nothing.

Usage: python -m app.cli.backfill_rfc_ids [--org ORG_ID]
"""

from __future__ import annotations

import argparse

from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import SEED_EMAILS
from app.services.backfill import backfill_rfc_message_ids


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        bind_org(session, org_id)
        result = backfill_rfc_message_ids(
            session,
            org_id=org_id,
            provider=FakeMailProvider.mailbox,
            messages=[s.message for s in SEED_EMAILS],
        )
    print(f"updated={result.updated} skipped={result.skipped}")


if __name__ == "__main__":
    main()
