"""In-memory MailProvider for tests and the demo seed. Never touches the network."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from app.domain.mail import InboundMessage, OutboundMessage
from app.mail.fixtures import SEED_EMAILS


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class FakeMailProvider:
    name = "fake"

    def __init__(self, messages: Iterable[InboundMessage] | None = None) -> None:
        self.messages: list[InboundMessage] = (
            list(messages) if messages is not None else [s.message for s in SEED_EMAILS]
        )
        self.sent: list[OutboundMessage] = []

    def fetch_new(self, since: datetime) -> list[InboundMessage]:
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        return sorted(
            (m for m in self.messages if _utc(m.received_at) > since),
            key=lambda m: _utc(m.received_at),
        )

    def send(self, message: OutboundMessage) -> str:
        self.sent.append(message)
        return f"fake-sent-{len(self.sent)}"
