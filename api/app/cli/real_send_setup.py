"""Dev-only setup for the real Gmail send check (stage 1 runbook, #66): store ONE test message from
your own mailbox, give your own address email consent, triage that one message into a draft.

It fetches only the message matching `from:me to:me subject:"Message-ID check" newer_than:1d` and
refuses if that matches none or several: no other mail is stored or sent to the LLM. Prints the
draft id and expected_version only. It never sends and never approves.

Usage (APP_ENV=development): python -m app.cli.real_send_setup --self-email ADDRESS [--org ORG_ID]
"""

from __future__ import annotations

import argparse
import os
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli.triage import deps_or_exit
from app.config import Settings
from app.db.models import DraftRecord, Message
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.consent import Channel
from app.domain.ids import is_valid_org_id
from app.domain.mailbox import stored_values
from app.flow.state import FlowDeps
from app.mail.gmail import GmailProvider
from app.services.contacts import upsert_contact
from app.services.ingest import fetch_and_store
from app.services.triage import triage_message

QUERY = 'from:me to:me subject:"Message-ID check" newer_than:1d'
ACTOR = "cli:real_send_setup"


class SetupRefused(Exception):
    """A safety check failed; nothing further was done."""


class _OneMessage:
    """The only provider the ingest path sees: it can fetch the one test message and nothing else."""

    name = "gmail"

    def __init__(self, gmail: GmailProvider, self_email: str) -> None:
        self._gmail = gmail
        self._self_email = self_email.strip().lower()
        self.mailbox = gmail.mailbox
        self.provider_id: str | None = None

    def fetch_new(self, since: datetime):  # noqa: ARG002 - the query, not the time, selects the message
        try:
            message = self._gmail.fetch_exactly_one(QUERY)
        except ValueError as exc:
            raise SetupRefused(str(exc)) from None
        if parseaddr(message.sender)[1].lower() != self._self_email:
            raise SetupRefused("the message is not from --self-email")
        self.provider_id = message.provider_id
        return [message]


def run(
    session: Session, gmail: GmailProvider, deps: FlowDeps, *, org_id: str, self_email: str
) -> tuple[uuid.UUID, int]:
    """Returns (draft id, expected_version). Raises SetupRefused when the check cannot proceed."""
    if not is_valid_org_id(org_id):
        raise SetupRefused("org id must be a lowercase slug or a UUID")
    one = _OneMessage(gmail, self_email)
    fetch_and_store(session, one, org_id=org_id, since=datetime.now(UTC) - timedelta(days=1), actor=ACTOR)
    message = session.scalar(
        select(Message).where(
            Message.org_id == org_id,
            Message.provider.in_(stored_values(one.mailbox)),
            Message.provider_id == one.provider_id,
        )
    )
    if message is None:
        raise SetupRefused("the test message was not stored")
    upsert_contact(session, org_id=org_id, email=self_email, consents=(Channel.EMAIL,), actor=ACTOR)
    session.commit()
    result = triage_message(session, message.id, deps)
    draft = session.scalar(select(DraftRecord).where(DraftRecord.message_id == message.id))
    if draft is None:
        raise SetupRefused(f"triage ended as {result.outcome}; no draft to send")
    return draft.id, draft.version


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-email", required=True, help="your own address (never printed)")
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    args = parser.parse_args(argv)
    if os.environ.get("APP_ENV") != "development":
        raise SystemExit("error: refusing to run unless APP_ENV=development")
    settings = Settings.from_env()
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    deps = deps_or_exit(settings, factory)
    gmail = GmailProvider.from_token(settings)
    with factory() as session:
        bind_org(session, args.org or settings.default_org_id)
        try:
            draft_id, version = run(
                session, gmail, deps, org_id=args.org or settings.default_org_id, self_email=args.self_email
            )
        except SetupRefused as exc:
            raise SystemExit(f"error: {exc}") from None
    print(f"draft_id={draft_id} expected_version={version}")


if __name__ == "__main__":
    main()
