"""The worker's step that sends notices to members (task 2.15, ADR 0045), for one org.

`tick` handles at most one notice, so triage, queued replies and the webhook get their turn in
between. A failed one waits for its own next attempt, and the others go on. A used-up daily limit
pauses this step until the next UTC day; a database error pauses it with a backoff.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.db.org import bind_org
from app.domain.notices import (
    DAILY_BUDGET,
    MIN_GAP_S,
    Email,
    NoticeError,
    NoticeResult,
    digest_day,
    next_day,
)
from app.domain.queue import backoff_delay
from app.services.notices import claim_next, email_or_cancel, finish, queue_digests, sent_today

LOOK_EVERY_S = 5.0
LOOK_WHILE_FULL_S = 60.0


class Client(Protocol):
    def deliver(self, notice_id: uuid.UUID, member_address: str, email: Email) -> NoticeResult: ...


class NoticeSender:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        client: Client,
        *,
        org_id: str,
        base_url: str,
        digest_hour: int,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self._sessions = sessions
        self._client = client
        self._org = org_id
        self._base_url = base_url
        self._digest_hour = digest_hour
        self._now = now
        self._clock = clock
        self._log = log
        self._failures = 0  # in a row, of the database
        self._resume_at = clock()
        self._full_until: datetime | None = None  # the daily limit is used up

    def tick(self) -> float:
        """One step. Returns the seconds until there may be something to do. Raises nothing but a
        crash (a BaseException)."""
        paused = self._resume_at - self._clock()
        if paused > 0:
            return paused
        try:
            wait = self._step()
        except Exception as exc:
            self._failures += 1
            if self._failures == 1:
                self._log(f"notices paused error={type(exc).__name__}; retrying")
            wait = backoff_delay(self._failures)
        else:
            self._failures = 0
        self._resume_at = self._clock() + wait
        return wait

    def _step(self) -> float:
        now = self._now()
        if (day := digest_day(now, self._digest_hour)) is not None:
            with self._session() as session:
                if added := queue_digests(session, self._org, day, now):
                    self._log(f"daily digest queued members={added}")
        if self._full(now):
            return LOOK_WHILE_FULL_S
        with self._session() as session:
            claim = claim_next(session, self._org, now)
        if claim is None:
            return LOOK_EVERY_S
        with self._session() as session:
            ready = email_or_cancel(session, claim, base_url=self._base_url, now=now)
        if ready is None:
            self._log(f"notice {claim.notice_id} cancelled")
            return 0.0
        started = time.monotonic()
        result = self._client.deliver(claim.notice_id, *ready)  # the network, with no session open
        latency_ms = int((time.monotonic() - started) * 1000)
        with self._session() as session:
            outcome = finish(session, claim, result, now=self._now(), latency_ms=latency_ms)
        self._log(
            f"notice {claim.notice_id} attempt={claim.attempt}"
            f" {outcome or 'not stored: the claim had run out'} ({result.error or result.http_status})"
        )
        # Resend counts for the whole account, so this also sees other orgs and the sign-in links.
        if result.error is NoticeError.QUOTA or (result.used_today or 0) >= DAILY_BUDGET:
            self._pause_for_the_day(now)
        return MIN_GAP_S

    def _full(self, now: datetime) -> bool:
        if self._full_until is not None and now < self._full_until:
            return True
        self._full_until = None
        with self._session() as session:
            if sent_today(session, self._org, now) < DAILY_BUDGET:
                return False
        self._pause_for_the_day(now)
        return True

    def _pause_for_the_day(self, now: datetime) -> None:
        self._full_until = next_day(now)
        self._log("the daily email limit is reached; notices wait for the next UTC day")

    def _session(self) -> Session:
        session = self._sessions()
        bind_org(session, self._org)
        return session
