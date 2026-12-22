"""Pure rules of the send layer (ADR 0007): stable Message-ID, staleness, resolution, error class."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.domain.drafts import body_hash
from app.domain.mail import SentCandidate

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


# The provider's clock and ours differ a little: look this far before the claim.
THREAD_SEARCH_SKEW = timedelta(minutes=2)

FOUND, AMBIGUOUS, MISS = "found", "ambiguous", "miss"


def normalize_body(text: str) -> str:
    """Line endings, and whitespace at both ends of the whole body: a provider may re-wrap a message
    in CRLF and add a final newline, and reading the Sent copy strips it (`parse_gmail_message`).
    Nothing inside the text is touched."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def normalized_body_hash(text: str) -> str:
    """The approval's body hash (`domain.drafts.body_hash`), taken over the normalized text."""
    return body_hash(normalize_body(text))


def _norm_subject(subject: str) -> str:
    return " ".join(subject.split()).casefold()


@dataclass(frozen=True)
class ThreadMatch:
    result: str  # found | ambiguous | miss
    provider_id: str | None
    candidates: int  # messages looked at
    similar: int  # of those, matching subject and recipients but not the body


def match_thread_candidates(
    candidates: Iterable[SentCandidate], *, to: str, subject: str, body: str
) -> ThreadMatch:
    """Is one of the messages we sent in the thread this draft's reply? (ADR 0023)

    Sender and time are never enough: a person may have replied by hand in the same thread. A
    candidate is the draft's message only if its normalized body hash, its recipient set and its
    subject all match. Exactly one such message is `found`. Two are `ambiguous` (a duplicate is
    already there). A message with the right subject and recipients but another body is NOT ours:
    it is `ambiguous` (a human may have answered), and the draft stays for a human. Otherwise `miss`.
    """
    wanted_to = frozenset({to.strip().lower()})
    wanted_subject = _norm_subject(subject)
    wanted_hash = normalized_body_hash(body)
    pool = list(candidates)
    full: list[SentCandidate] = []
    similar = 0
    for c in pool:
        if c.recipients != wanted_to or _norm_subject(c.subject) != wanted_subject:
            continue
        if normalized_body_hash(c.body) == wanted_hash:
            full.append(c)
        else:
            similar += 1
    if len(full) == 1:
        return ThreadMatch(FOUND, full[0].provider_id, len(pool), similar)
    if full or similar:
        return ThreadMatch(AMBIGUOUS, None, len(pool), similar)
    return ThreadMatch(MISS, None, len(pool), 0)
