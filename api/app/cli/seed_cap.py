"""Put synthetic messages in one local org, to see triage stop at the monthly cap (docs/deploy.md).

Usage: python -m app.cli.seed_cap --name "Cap test" [--count 55]

Connects with DATABASE_URL, which must be the database owner's: it looks the org up by its name,
stores new messages from one made-up sender who consents to email, and prints the org's id and
nothing else. It calls no model: run `app.cli.triage --org <id>` next.
"""

from __future__ import annotations

import argparse
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Message, Org
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.consent import Channel
from app.domain.mailbox import FAKE_MAILBOX
from app.services.contacts import upsert_contact

SENDER = "cap.test@example.com"
# One more than the Free cap would do; a few more show that several are waiting.
DEFAULT_COUNT = 55


def seed(session: Session, name: str, count: int) -> str:
    """The id of the org called `name`, which now has `count` more `new` messages."""
    found = list(session.scalars(select(Org.org_id).where(Org.name == name)))
    if len(found) != 1:
        raise SystemExit(f"error: {len(found)} organizations have that name; exactly one is needed")
    org_id = found[0]
    bind_org(session, org_id)
    now = datetime.now(UTC)
    for number in range(1, count + 1):
        key = uuid.uuid4().hex
        session.add(
            Message(
                org_id=org_id,
                provider=FAKE_MAILBOX,
                provider_id=f"cap-{key}",
                thread_id=f"cap-{key}",
                sender=SENDER,
                subject=f"Synthetic question {number}",
                body="Hello, could you tell me your opening hours? This is a made-up message.",
                received_at=now,
            )
        )
    upsert_contact(session, org_id=org_id, email=SENDER, consents=(Channel.EMAIL,), actor="seed_cap")
    session.commit()
    return org_id


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--name", required=True, help="the organization's name, as the web app shows it")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="how many messages")
    args = parser.parse_args(argv)
    factory = make_sessionmaker(make_engine(Settings.from_env().require_database_url()))
    with factory() as session:
        print(seed(session, args.name, args.count))


if __name__ == "__main__":
    main()
