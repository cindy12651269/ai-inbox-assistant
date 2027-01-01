"""Dev-only live check of the Outlook provider (task 2.18b, ADR 0032), for your own test address.

It never sends and never approves: a person does both in the web app (docs/deploy.md).

Usage, with APP_ENV=development and MAIL_PROVIDER=outlook:
    python -m app.cli.outlook_check prepare --to ADDRESS [--org ORG_ID]
        records email consent for that one address
    python -m app.cli.outlook_check verify --to ADDRESS [--org ORG_ID] [--moved]
        reads what Microsoft holds of the newest reply sent to it; `--moved` after you have moved
        that reply out of Sent Items

Neither prints an address, a token or mail text.
"""

from __future__ import annotations

import argparse
import os
import re
from typing import NoReturn

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Contact, DraftRecord, Message
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.consent import Channel
from app.domain.ids import is_valid_org_id
from app.domain.mailbox import stored_values
from app.mail.outlook import OutlookProvider
from app.send.providers import make_provider
from app.services.contacts import upsert_contact

ACTOR = "cli:outlook_check"
# One plain address: no list, no display name, no angle brackets.
_ONE_ADDRESS = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+")


class Refused(Exception):
    """Safe to print: it names no address and no mail."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would repeat what was typed
        raise SystemExit("error: usage: outlook_check {prepare|verify} --to ADDRESS [--org ORG] [--moved]")


def prepare(session: Session, *, org_id: str, to: str) -> None:
    """Email consent for one address, through the contact service, so that it is audited. An
    opt-out or a revocation is never undone, and other consents are kept. Commits."""
    contact = session.scalar(select(Contact).where(Contact.org_id == org_id, Contact.email == to))
    if contact is not None and contact.opted_out:
        raise Refused("this contact has opted out; nothing changed")
    if contact is not None and Channel.EMAIL in contact.revoked:
        raise Refused("this contact has revoked the consent to email; nothing changed")
    consents = {Channel.EMAIL} | {Channel(c) for c in (contact.consents if contact else [])}
    upsert_contact(
        session,
        org_id=org_id,
        email=to,
        consents=consents,
        timezone=contact.timezone if contact else "UTC",
        actor=ACTOR,
    )
    session.commit()


def verify(
    session: Session, provider: OutlookProvider, *, org_id: str, to: str, moved: bool
) -> list[tuple[str, bool]]:
    """(what was checked, whether it holds) for the newest reply sent to `to`. Reads only."""
    rows = session.execute(
        select(DraftRecord, Message)
        .join(Message, Message.id == DraftRecord.message_id)
        .where(DraftRecord.org_id == org_id, DraftRecord.status == "sent")
        .order_by(DraftRecord.sent_at.desc())
    )
    # The sender as the send layer reads it: Outlook stores the bare address.
    found = next(((d, m) for d, m in rows if m.sender.strip().lower() == to), None)
    if found is None:
        raise Refused("no sent reply to that address in this org; approve and send one first")
    draft, message = found
    if message.provider not in stored_values(provider.mailbox):
        raise Refused("that reply went through another mailbox than the one signed in")
    sent_id = draft.provider_message_id
    if not sent_id or not draft.outbound_message_id:
        raise Refused("the sent draft has no provider id stored")

    sent = provider.read_message(sent_id)
    checks = [("the id stored at sending still finds the reply", sent is not None)]
    if sent is None:
        return checks
    in_sent = sent.get("parentFolderId") == provider.sent_folder_id()
    checks.append(
        ("the reply was moved out of Sent Items", not in_sent)
        if moved
        else ("the reply is in Sent Items", in_sent)
    )
    checks.append(
        (
            "the property search finds exactly this reply",
            provider.find_anywhere(draft.outbound_message_id) == [sent_id],
        )
    )
    if not moved:
        checks.append(
            (
                "the app's own search of Sent Items finds it",
                provider.find_sent(draft.outbound_message_id) == sent_id,
            )
        )
    original = provider.read_message(message.provider_id)
    checks.append(
        (
            "the reply is in the conversation of the message it answers",
            original is not None
            and sent.get("conversationId") == original.get("conversationId") == message.thread_id,
        )
    )
    recipients = {
        field: [
            ((r or {}).get("emailAddress") or {}).get("address", "").lower() for r in sent.get(field) or []
        ]
        for field in ("toRecipients", "ccRecipients", "bccRecipients")
    }
    checks.append(
        (
            "the only recipient is your address",
            recipients == {"toRecipients": [to], "ccRecipients": [], "bccRecipients": []},
        )
    )
    return checks


def main(argv: list[str] | None = None) -> None:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("command", choices=("prepare", "verify"))
    parser.add_argument("--to", action="append", default=[], help="your own test address")
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--moved", action="store_true")
    args = parser.parse_args(argv)
    if os.environ.get("APP_ENV") != "development":
        raise SystemExit("error: refusing to run unless APP_ENV=development")
    if (os.environ.get("MAIL_PROVIDER") or "").strip().lower() != "outlook":
        raise SystemExit("error: refusing to run unless MAIL_PROVIDER=outlook")
    to = args.to[0].strip().lower() if len(args.to) == 1 else ""
    if not _ONE_ADDRESS.fullmatch(to):
        raise SystemExit("error: give exactly one address with --to")

    try:
        settings = Settings.from_env()
        org_id = args.org or settings.default_org_id
        if not is_valid_org_id(org_id):
            raise Refused("org id must be a lowercase slug or a UUID")
        with make_sessionmaker(make_engine(settings.require_database_url()))() as session:
            bind_org(session, org_id)
            if args.command == "prepare":
                prepare(session, org_id=org_id, to=to)
                print("consent recorded for one address")
                return
            provider = make_provider(settings, require_send=False)
            checks = verify(session, provider, org_id=org_id, to=to, moved=args.moved)
    except Refused as exc:
        raise SystemExit(f"error: {exc}") from None
    except Exception as exc:
        # A database or HTTP error can repeat the address or an id: its type and status only.
        status = getattr(exc, "status", None)
        raise SystemExit(f"error: {type(exc).__name__}{f' HTTP {status}' if status else ''}") from None
    for what, holds in checks:
        print(f"{'PASS' if holds else 'FAIL'}  {what}")
    if not all(holds for _, holds in checks):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
