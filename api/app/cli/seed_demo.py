"""Load the synthetic demo inbox through the same ingestion path as real mail, then triage it.

Also seeds one contact per demo sender: email consent for all of them except one with no
consent and one opted out, so every send-layer path can be shown (sent / blocked).

Usage: python -m app.cli.seed_demo [--org ORG_ID] [--no-triage]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime

from app.cli.kb import embedder_or_exit
from app.cli.triage import deps_or_exit, summary
from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.consent import Channel
from app.fixtures import KB_DIR
from app.llm.embeddings import Embedder
from app.llm.factory import describe
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import SEED_EMAILS
from app.services import kb
from app.services.contacts import upsert_contact
from app.services.ingest import fetch_and_store
from app.services.triage import triage_new

# Demo senders without email consent / opted out (synthetic addresses).
NO_CONSENT = "newsletter@example.net"
OPTED_OUT = "procurement@northwind.example.org"


def seed_contacts(session, org_id: str) -> dict[str, int]:
    senders = sorted({s.message.sender.lower() for s in SEED_EMAILS})
    for address in senders:
        upsert_contact(
            session,
            org_id=org_id,
            email=address,
            consents=() if address == NO_CONSENT else (Channel.EMAIL,),
            opted_out=address == OPTED_OUT,
            actor="seed_demo",
        )
    session.commit()
    return {"contacts": len(senders)}


def seed_knowledge_base(session, embedder: Embedder, org_id: str) -> int:
    """Ingest the synthetic demo files; a file already there unchanged costs no model call."""
    files = sorted(KB_DIR.glob("*.md"))
    for path in files:
        kb.ingest(session, embedder, org_id=org_id, source=path.name, content=path.read_bytes())
    return len(files)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--no-triage", action="store_true", help="store only; skip the triage flow")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    # Built before fetching, so a bad model setting fails before anything is stored.
    deps = None if args.no_triage else deps_or_exit(settings, factory)
    embedder = embedder_or_exit(settings)
    with factory() as session:
        bind_org(session, org_id)
        result = fetch_and_store(
            session,
            FakeMailProvider(),
            org_id=org_id,
            since=datetime(1970, 1, 1, tzinfo=UTC),
            actor="seed_demo",
        )
        print(f"fetched={result.fetched} stored={result.stored} duplicates={result.duplicates}")
        print(f"documents={result.documents_stored} (run `python -m app.cli.extract` to read them)")
        print(f"contacts={seed_contacts(session, org_id)['contacts']}")
        # Before triage, so the drafts can cite it.
        print(f"kb_documents={seed_knowledge_base(session, embedder, org_id)}")
        if deps is not None:
            print(describe(deps.llm, settings))
            print(summary(triage_new(session, deps, org_id=org_id)))


if __name__ == "__main__":
    main()
