"""Reconcile drafts whose send outcome is unknown: `send_unknown`, or `sending` past the lease.

Never sends. A draft found in the mailbox by its Message-ID becomes `sent`; the rest stay
`send_unknown` for a human (POST /drafts/{id}/resolve-send). `refused` counts the drafts of another
mailbox than the configured one, or of one that could not be identified.

Usage: python -m app.cli.reconcile_sends [--org ORG_ID]
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.send.providers import make_provider
from app.send.service import SYSTEM_RECONCILE, SendRefused, reconcile, stale_or_unknown
from app.services.review import Conflict


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    lease = timedelta(seconds=settings.send_lease_s)
    provider = make_provider(settings)
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    counts: Counter[str] = Counter()
    with factory() as session:
        bind_org(session, org_id)
        now = datetime.now(UTC)
        for draft_id in stale_or_unknown(session, org_id, now, lease):
            try:
                result = reconcile(
                    session,
                    provider,
                    org_id=org_id,
                    draft_id=draft_id,
                    actor=SYSTEM_RECONCILE,
                    now=now,
                    lease=lease,
                )
                counts[result.outcome] += 1
            except SendRefused:  # the wrong or an unknown mailbox: nothing will move until it is set
                counts["refused"] += 1
            except Conflict:
                counts["skipped"] += 1
    print(" ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to reconcile")


if __name__ == "__main__":
    main()
