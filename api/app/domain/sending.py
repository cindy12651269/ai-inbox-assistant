"""Pure rules of the send layer (ADR 0007): stable Message-ID, staleness, resolution, error class."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

# The domain is reserved (RFC 2606), so the id can never collide with a real host's ids.
MESSAGE_ID_DOMAIN = "ai-inbox.invalid"
DEFAULT_SEND_LEASE = timedelta(minutes=10)
_RE = ("re:", "aw:", "sv:")


def outbound_message_id(draft_id: uuid.UUID | str) -> str:
    """The one RFC 5322 Message-ID a draft's reply carries, on every attempt.

    Stable per draft, so a message that left on any attempt can be found again with the same id
    before another attempt is allowed.
    """
    return f"<draft-{draft_id}@{MESSAGE_ID_DOMAIN}>"


def reply_subject(subject: str) -> str:
    subject = subject.strip()
    if subject.lower().startswith(_RE):
        return subject
    return f"Re: {subject}" if subject else "Re:"


def claim_is_stale(claimed_at: datetime | None, now: datetime, lease: timedelta) -> bool:
    """A `sending` claim older than the lease: its process is presumed dead (crash or hang)."""
    return claimed_at is not None and claimed_at <= now - lease


def may_resolve_not_sent(claimed_at: datetime | None, now: datetime, lease: timedelta, found: bool) -> bool:
    """A human may declare a `send_unknown` draft not sent only when the last claim is older than
    the lease (search has had time to catch up) and the provider still cannot find the message."""
    return claim_is_stale(claimed_at, now, lease) and not found


def http_status_is_definite_refusal(status: int | None) -> bool:
    """A provider HTTP status that proves the message was not accepted.

    4xx means the request was refused, except 408 (request timeout): the server may have accepted
    it before timing out. 5xx, no status (connection error, timeout) and anything else are
    ambiguous: the message may have left.
    """
    return status is not None and 400 <= status < 500 and status != 408
