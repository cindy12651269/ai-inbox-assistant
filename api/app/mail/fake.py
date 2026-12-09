"""In-memory MailProvider for tests and the demo seed. Never touches the network.

Tests can inject the failure modes the send layer must survive:

- `fail_next = "rejected"`: the next send raises SendRejected and nothing is sent.
- `fail_next = "timeout_not_sent"`: raises TimeoutError, nothing is sent (ambiguous to the caller).
- `fail_next = "timeout_after_send"`: the message is sent, then TimeoutError (ambiguous).
- `fail_next = "crash_after_send"`: the message is sent, then `SimulatedCrash` (a BaseException,
  like a killed process: the send layer's `except Exception` never sees it).

`search_lag` simulates a mailbox search index that lags: a sent message is found by `find_sent`
only once `clock()` is at least `search_lag` past the moment it was sent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.domain.mail import InboundMessage, OutboundMessage, SendRejected
from app.mail.fixtures import SEED_EMAILS


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class SimulatedCrash(BaseException):
    """The process died: raised by the fake to simulate a crash, never caught by app code."""


@dataclass(frozen=True)
class SentRecord:
    provider_id: str
    message: OutboundMessage
    at: datetime


FAILURE_MODES = ("rejected", "timeout_not_sent", "timeout_after_send", "crash_after_send")


class FakeMailProvider:
    name = "fake"

    def __init__(
        self,
        messages: Iterable[InboundMessage] | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        search_lag: timedelta = timedelta(0),
    ) -> None:
        self.messages: list[InboundMessage] = (
            list(messages) if messages is not None else [s.message for s in SEED_EMAILS]
        )
        self.records: list[SentRecord] = []
        self.clock = clock or (lambda: datetime.now(UTC))
        self.search_lag = search_lag
        self.fail_next: str | None = None
        # Called with each message right after it counts as sent (tests capture state there).
        self.on_send: Callable[[OutboundMessage], None] | None = None

    @property
    def sent(self) -> list[OutboundMessage]:
        return [r.message for r in self.records]

    def fetch_new(self, since: datetime) -> list[InboundMessage]:
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        return sorted(
            (m for m in self.messages if _utc(m.received_at) > since),
            key=lambda m: _utc(m.received_at),
        )

    def send(self, message: OutboundMessage) -> str:
        mode, self.fail_next = self.fail_next, None
        if mode == "rejected":
            raise SendRejected("fake provider refused the message")
        if mode == "timeout_not_sent":
            raise TimeoutError("fake provider timed out before accepting")
        provider_id = f"fake-sent-{len(self.records) + 1}"
        self.records.append(SentRecord(provider_id, message, _utc(self.clock())))
        if self.on_send is not None:
            self.on_send(message)
        if mode == "timeout_after_send":
            raise TimeoutError("fake provider timed out after accepting")
        if mode == "crash_after_send":
            raise SimulatedCrash("process died after the provider accepted the message")
        return provider_id

    def find_sent(self, message_id: str) -> str | None:
        now = _utc(self.clock())
        for r in self.records:
            if r.message.message_id == message_id and r.at + self.search_lag <= now:
                return r.provider_id
        return None
