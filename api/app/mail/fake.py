"""In-memory MailProvider for tests and the demo seed. Never touches the network.

Tests can inject the failure modes the send layer must survive:

- `fail_next = "rejected"`: the next send raises SendRejected and nothing is sent.
- `fail_next = "timeout_not_sent"`: raises TimeoutError, nothing is sent (ambiguous to the caller).
- `fail_next = "timeout_after_send"`: the message is sent, then TimeoutError (ambiguous).
- `fail_next = "crash_after_send"`: the message is sent, then `SimulatedCrash` (a BaseException,
  like a killed process: the send layer's `except Exception` never sees it).

`rewrites_message_id` simulates Gmail replacing our Message-ID: `find_sent` never matches, but
`list_sent_in_thread` still lists the message. `add_manual_reply` adds a message a person sent by
hand in a thread (not through the send layer).

`search_lag` simulates a mailbox search index that lags: a sent message is found by `find_sent`
only once `clock()` is at least `search_lag` past the moment it was sent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.domain.mail import InboundMessage, OutboundMessage, SendRejected, SentCandidate
from app.domain.mailbox import FAKE_MAILBOX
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
    mailbox = FAKE_MAILBOX
    miss_proves_not_sent = True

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
        self.rewrites_message_id = False
        self.manual_replies: list[tuple[str, SentCandidate]] = []  # (thread_id, message)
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

    def add_manual_reply(
        self, thread_id: str, *, to: str, subject: str, body: str, at: datetime | None = None
    ) -> str:
        provider_id = f"fake-manual-{len(self.manual_replies) + 1}"
        sent_at = _utc(at or self.clock())
        candidate = SentCandidate(provider_id, subject, frozenset({to.lower()}), body, sent_at)
        self.manual_replies.append((thread_id, candidate))
        return provider_id

    def list_sent_in_thread(self, thread_id: str, after: datetime) -> list[SentCandidate]:
        now, after = _utc(self.clock()), _utc(after)
        out = [
            SentCandidate(
                r.provider_id, r.message.subject, frozenset({r.message.to.lower()}), r.message.body, r.at
            )
            for r in self.records
            if r.message.thread_id == thread_id and r.at >= after and r.at + self.search_lag <= now
        ]
        out += [c for t, c in self.manual_replies if t == thread_id and c.sent_at >= after]
        return out

    def find_sent(self, message_id: str) -> str | None:
        if self.rewrites_message_id:
            return None
        now = _utc(self.clock())
        for r in self.records:
            if r.message.message_id == message_id and r.at + self.search_lag <= now:
                return r.provider_id
        return None
