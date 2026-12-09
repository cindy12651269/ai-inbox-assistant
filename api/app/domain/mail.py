"""Mailbox abstraction. Gmail comes first; Outlook and IMAP implement the same protocol later."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class InboundMessage:
    provider_id: str
    thread_id: str
    sender: str
    subject: str
    body: str
    received_at: datetime
    attachments: tuple[str, ...] = field(default_factory=tuple)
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


class SendRejected(Exception):
    """The provider definitely did not accept the message (e.g. HTTP 4xx other than 408).

    Any other exception from `send` is ambiguous: the message may have left.
    """


class MailProvider(Protocol):
    name: str

    def fetch_new(self, since: datetime) -> list[InboundMessage]: ...

    def send(self, message: OutboundMessage) -> str:
        """Send and return the provider's message id. Raise SendRejected only when the message
        was definitely not accepted."""
        ...

    def find_sent(self, message_id: str) -> str | None:
        """The provider id of a sent message carrying this Message-ID header, or None."""
        ...
