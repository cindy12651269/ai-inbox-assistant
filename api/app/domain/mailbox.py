"""Which mailbox a message came from, and whether a reply may leave through the configured one
(task 2.7, ADR 0032). Pure.

`messages.provider` holds the mailbox identity: `fake`, or `<kind>:<16 hex>` of the account. Rows
stored before 2.7 hold a bare `gmail`, which names no account.
"""

from __future__ import annotations

import hashlib
import re

FAKE_MAILBOX = "fake"
LEGACY_GMAIL = "gmail"
_ACCOUNT_MAILBOX = re.compile(r"(gmail|outlook|imap):[0-9a-f]{16}")


class MailboxUnknown(Exception):
    """A provider could not say which mailbox it is. Never treated as a match."""


def mailbox_id(kind: str, account: str) -> str:
    """The identity of an account. The account is hashed: it is usually an email address."""
    account = account.strip().lower()
    if not account:
        raise MailboxUnknown(f"no account name for the {kind} mailbox")
    value = f"{kind}:{hashlib.sha256(account.encode()).hexdigest()[:16]}"
    return require_mailbox(value)


def require_mailbox(value: object) -> str:
    """`value` if it is a mailbox identity a provider may have, else MailboxUnknown."""
    if isinstance(value, str) and (value == FAKE_MAILBOX or _ACCOUNT_MAILBOX.fullmatch(value)):
        return value
    raise MailboxUnknown("the provider did not give a mailbox identity")


def stored_values(mailbox: str) -> tuple[str, ...]:
    """The `messages.provider` values that mean this mailbox."""
    mailbox = require_mailbox(mailbox)
    if mailbox.startswith(f"{LEGACY_GMAIL}:"):
        return (mailbox, LEGACY_GMAIL)  # an old row names no account: any Gmail one (ADR 0032)
    return (mailbox,)


def same_mailbox(stored: str, mailbox: str) -> bool:
    """Whether a message stored as `stored` was received by `mailbox`. Anything unknown is not."""
    return stored in stored_values(mailbox)
