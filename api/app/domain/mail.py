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


@dataclass(frozen=True)
class OutboundMessage:
    to: str
    subject: str
    body: str
    in_reply_to: str | None = None


class MailProvider(Protocol):
    name: str

    def fetch_new(self, since: datetime) -> list[InboundMessage]: ...

    def send(self, message: OutboundMessage) -> str:
        """Send and return the provider's message id."""
        ...
