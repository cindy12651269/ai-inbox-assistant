"""The worker's step that pushes validated extractions (task 2.10, ADR 0042), for one org.

`tick` handles at most one delivery, so triage and queued replies get their turn in between. A failed
delivery waits for its own next attempt, and the others go on. A database error pauses this step only.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.db.org import bind_org
from app.domain.extraction_push import PushResult
from app.domain.queue import backoff_delay
from app.services.extraction_push import body_or_cancel, claim_next, finish

LOOK_EVERY_S = 5.0


class Client(Protocol):
    def deliver(self, event_id: uuid.UUID, body: bytes) -> PushResult: ...


class Pusher:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        client: Client,
        *,
        org_id: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self._sessions = sessions
        self._client = client
        self._org = org_id
        self._now = now
        self._clock = clock
        self._log = log
        self._failures = 0  # in a row, of the database
        self._resume_at = clock()

    def tick(self) -> float:
        """One step. Returns the seconds until there may be something to do: 0 to go on at once.
        Raises nothing but a crash (a BaseException)."""
        paused = self._resume_at - self._clock()
        if paused > 0:
            return paused
        try:
            wait = self._step()
        except Exception as exc:
            self._failures += 1
            if self._failures == 1:
                self._log(f"extraction webhook paused error={type(exc).__name__}; retrying")
            wait = backoff_delay(self._failures)
            self._resume_at = self._clock() + wait
            return wait
        self._failures = 0
        return wait

    def _step(self) -> float:
        with self._session() as session:
            claim = claim_next(session, self._org, self._now())
        if claim is None:
            return LOOK_EVERY_S
        with self._session() as session:
            body = body_or_cancel(session, claim)
        if body is None:
            self._log(f"extraction {claim.extraction_id} changed; its delivery is cancelled")
            return 0.0
        started = time.monotonic()
        result = self._client.deliver(claim.delivery_id, body)  # the network, with no session open
        latency_ms = int((time.monotonic() - started) * 1000)
        with self._session() as session:
            outcome = finish(session, claim, result, now=self._now(), latency_ms=latency_ms)
        why = result.http_status or result.error
        self._log(
            f"extraction {claim.extraction_id} webhook attempt={claim.attempt}"
            f" {outcome or 'not stored: the claim had run out'} ({why})"
        )
        return 0.0

    def _session(self) -> Session:
        session = self._sessions()
        bind_org(session, self._org)
        return session
