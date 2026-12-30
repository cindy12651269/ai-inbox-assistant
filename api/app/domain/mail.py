"""Mailbox abstraction. Gmail comes first; Outlook and IMAP implement the same protocol later."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class InboundAttachment:
    """A file on a message. `load` fetches its bytes and may use the network, so it is called only
    for messages that are not stored yet, and never inside a database transaction (ADR 0008)."""

    filename: str
    content_type: str  # as declared by the sender; never trusted
    load: Callable[[], bytes] = field(repr=False, compare=False)
    size: int | None = None  # as declared by the provider, if known
    inline: bool = False  # Content-Disposition: inline


@dataclass(frozen=True)
class InboundMessage:
    provider_id: str
    thread_id: str
    sender: str
    subject: str
    body: str
    received_at: datetime
    attachments: tuple[InboundAttachment, ...] = field(default_factory=tuple)
    # RFC 5322 Message-ID header of the message, if the provider gives one (threads replies).
    rfc_message_id: str | None = None


@dataclass(frozen=True)
class OutboundMessage:
    to: str
    subject: str
    body: str
    in_reply_to: str | None = None
    references: str | None = None
    thread_id: str | None = None  # the provider's thread to reply in
    message_id: str | None = None  # our own Message-ID header, used to find the message again
    # The provider's id of the message being answered (Outlook builds the reply from it).
    in_reply_to_provider_id: str | None = None


@dataclass(frozen=True)
class SentCandidate:
    """A message we (the mailbox owner) sent in a thread, as the provider reports it."""

    provider_id: str
    subject: str
    recipients: frozenset[str]  # lowercase addresses: To, Cc and Bcc
    body: str  # plain text
    sent_at: datetime


class SendRejected(Exception):
    """The provider definitely did not accept the message (e.g. HTTP 4xx other than 408).

    Any other exception from `send` is ambiguous: the message may have left.
    """


# A longer body is cut, and says so: the reviewer and the model must know that text is missing.
MAX_BODY_CHARS = 100_000
CUT_NOTE = "\n\n[Cut here: the message is longer than 100,000 characters. The rest was not stored.]"


def limit_body(text: str) -> str:
    return text if len(text) <= MAX_BODY_CHARS else text[:MAX_BODY_CHARS] + CUT_NOTE


class MailProvider(Protocol):
    name: str
    # Whether a sent message always shows up in the mailbox, so that not finding it (after the
    # lease) lets a person declare it not sent. False where the copy is ours to save (SMTP).
    miss_proves_not_sent: bool

    @property
    def mailbox(self) -> str:
        """The identity of the account this provider reads and sends from (`domain.mailbox`).
        It may use the network the first time. Raise rather than guess."""
        ...

    def fetch_new(self, since: datetime) -> list[InboundMessage]: ...

    def send(self, message: OutboundMessage) -> str:
        """Send and return the provider's message id. Raise SendRejected only when the message
        was definitely not accepted."""
        ...

    def find_sent(self, message_id: str) -> str | None:
        """The provider id of a sent message carrying this Message-ID header, or None."""
        ...

    def list_sent_in_thread(self, thread_id: str, after: datetime) -> list[SentCandidate]:
        """Messages sent from this mailbox in the thread at or after `after`. Read-only. Used only
        as a fallback when a provider rewrote our Message-ID (ADR 0023); never trusted by itself."""
        ...
