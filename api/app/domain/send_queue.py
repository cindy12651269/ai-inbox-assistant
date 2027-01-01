"""A queued send (task 2.9, ADR 0035). Pure.

A reviewer pressed Send, and quiet hours or the frequency limit said "later". The request names who
asked and exactly what for: one approved text of one version of the draft. It is not an approval and
not a permission: when it is due, every check of a send runs again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.domain.drafts import REVIEWER_PREFIX, SENDABLE, DraftStatus

# A request that could not leave within this long of its first due time goes back to the reviewer,
# so that a worker that was off for weeks sends nothing stale. Never extended.
EXPIRY = timedelta(hours=24)
# Still queued this long after it was due: the page says that it is late.
OVERDUE = timedelta(minutes=15)

# A send worker says once a minute that it is there. Seen within this long, it counts as running.
WORKER_SEEN = timedelta(minutes=3)

QUEUED_STATE, OVERDUE_STATE, EXPIRED_STATE = "queued", "overdue", "expired"


@dataclass(frozen=True)
class SendRequest:
    id: uuid.UUID
    requested_by: str  # reviewer:<id>, who the claim will name
    requested_at: datetime
    body_hash: str
    version: int
    expires_at: datetime

    def matches(self, *, status: str, version: int, approved_hash: str | None) -> bool:
        """Whether the draft is still the one the reviewer asked to send. A draft claimed by code
        that does not know the queue keeps its request but not its version."""
        return DraftStatus(status) in SENDABLE and version == self.version and approved_hash == self.body_hash


def new_request(
    *, requested_by: str, now: datetime, due: datetime, body_hash: str, version: int
) -> SendRequest:
    return SendRequest(uuid.uuid4(), requested_by, now, body_hash, version, due + EXPIRY)


def queue_state(due: datetime, expires_at: datetime, now: datetime) -> str:
    if now >= expires_at:
        return EXPIRED_STATE
    return OVERDUE_STATE if now >= due + OVERDUE else QUEUED_STATE


def worker_running(seen_at: datetime | None, now: datetime) -> bool:
    """`seen_at` may be a little ahead of `now`: the worker may run on another computer."""
    return seen_at is not None and abs(now - seen_at) <= WORKER_SEEN


def reviewer_uuid(actor: str) -> uuid.UUID | None:
    """The signed-in user behind `reviewer:<uuid>`, or None for anything else."""
    if not actor.startswith(REVIEWER_PREFIX):
        return None
    try:
        return uuid.UUID(actor.removeprefix(REVIEWER_PREFIX))
    except ValueError:
        return None
