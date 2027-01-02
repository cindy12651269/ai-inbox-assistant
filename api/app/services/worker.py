"""The background worker for one org (task 2.5, ADR 0029): the messages table is the queue.

A waiting message is a `new` one. Each `tick` fetches mail when it is due and then triages at most
one message, so a fetch error never stops triage and a model outage never stops fetching. Claims
(ADR 0006) make two workers safe. The worker never approves anything. It sends only what a reviewer
queued, and only if it is given a `dispatch` step (ADR 0035): one reply a tick, before triage, with
its own pauses, so that a model outage does not hold replies back and a mail error does not stop triage.
With a `push` step it also pushes validated extractions to a webhook (ADR 0042), with a `crm` step it
tells the CRM about approved replies (ADR 0046), with a `notify` step it emails members their
notices (ADR 0047), and with an `account` step it creates the invoices that a person confirmed
(ADR 0048): one a tick each, likewise, in this order.

Nothing is written or printed for a tick that only waits: idle, paused or at the monthly cap.
"""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.db.audit import record
from app.db.org import bind_org
from app.domain.ids import is_valid_org_id
from app.domain.queue import QueueHealth, backoff_delay
from app.flow.state import FlowDeps
from app.llm.transient import is_provider_wide, retry_after_s
from app.retrieval.postgres import KnowledgeBaseError
from app.services.billing import counted_messages, has_room_for_new
from app.services.ingest import IngestResult
from app.services.triage import (
    CAPPED,
    SKIPPED,
    ClaimLostError,
    give_up,
    triage_message,
    waiting_ids,
)

POLL_S = 5.0  # how often an idle worker looks for new messages
FETCH_EVERY_S = 60.0

Fetch = Callable[[Session], IngestResult]


class StopSignal(Protocol):
    """`threading.Event` is one."""

    def is_set(self) -> bool: ...

    def wait(self, timeout: float, /) -> object: ...


class Worker:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        deps: FlowDeps,
        *,
        org_id: str,
        fetch: Fetch | None = None,
        dispatch: Callable[[], float] | None = None,
        push: Callable[[], float] | None = None,
        crm: Callable[[], float] | None = None,
        notify: Callable[[], float] | None = None,
        account: Callable[[], float] | None = None,
        poll_s: float = POLL_S,
        fetch_every_s: float = FETCH_EVERY_S,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        if not is_valid_org_id(org_id):
            raise ValueError("org_id must be a lowercase slug or a UUID")
        self._sessions = sessions
        self._deps = replace(deps, defer_outages=True)
        self._org = org_id
        self._fetch = fetch
        self._steps = [step for step in (dispatch, push, crm, notify, account) if step is not None]
        self._poll_s = poll_s
        self._fetch_every_s = fetch_every_s
        self._clock = clock
        self._log = log
        self._health = QueueHealth()
        self._resume_at = clock()  # no model call before this
        self._outage_since: float | None = None  # set once the outage is announced
        self._capped = False
        self._next_fetch = clock()
        self._fetch_failures = 0
        self._broken = 0  # ticks in a row that failed outside a triage run

    def run(self, stop: StopSignal) -> None:
        """Work until `stop` is set. The message, fetch or send in progress is finished first."""
        while not stop.is_set():
            wait = self.tick(stop)
            if wait > 0:
                stop.wait(wait)

    def tick(self, stop: StopSignal | None = None) -> float:
        """One step. Returns the seconds until there is something to do: 0 to go on at once."""
        self._fetch_if_due()
        if stop is not None and stop.is_set():
            return 0.0
        next_step = math.inf
        for step in self._steps:
            next_step = min(next_step, step())
            if stop is not None and stop.is_set():
                return 0.0
        try:
            wait = self._triage_one()
            self._broken = 0
        except Exception as exc:  # the database, most likely: try again later
            self._broken += 1
            if self._broken == 1:
                self._log(f"worker error={type(exc).__name__}; retrying")
            wait = backoff_delay(self._broken)
        if self._fetch is not None:
            wait = min(wait, max(self._next_fetch - self._clock(), 0.0))
        return min(wait, next_step)

    def _fetch_if_due(self) -> None:
        if self._fetch is None or self._clock() < self._next_fetch:
            return
        try:
            with self._sessions() as session:
                bind_org(session, self._org)
                result = self._fetch(session)
        except Exception as exc:
            self._fetch_failures += 1
            if self._fetch_failures == 1:
                self._log(f"fetch failing error={type(exc).__name__}; retrying")
            delay = max(self._fetch_every_s, backoff_delay(self._fetch_failures))
            self._next_fetch = self._clock() + delay
            return
        if self._fetch_failures:
            self._log("fetch working again")
        self._fetch_failures = 0
        if result.stored:
            self._log(f"fetched stored={result.stored}")
        self._next_fetch = self._clock() + self._fetch_every_s

    def _triage_one(self) -> float:
        paused = self._resume_at - self._clock()
        if paused > 0:
            return paused
        with self._sessions() as session:
            bind_org(session, self._org)
            waiting = self._runnable(session)
            if not waiting:
                return self._poll_s
            message_id = self._health.choose(waiting)
            try:
                result = triage_message(session, message_id, self._deps)
            except ClaimLostError:
                return 0.0
            except Exception as exc:
                return self._failed(session, message_id, exc)
            if result.outcome == SKIPPED:  # another worker has it
                return 0.0
            if result.outcome == CAPPED:
                self._capped = True
                self._log("monthly cap reached; new messages wait")
                return 0.0
            self._log(f"message {message_id} {result.outcome}")
            # With every step reused the model was not asked: that says nothing about an outage or
            # about which message is at fault (ADR 0030).
            if result.model_calls:
                self._succeeded(session, message_id)
            return 0.0

    def _runnable(self, session: Session) -> list[uuid.UUID]:
        """The queue, without what the monthly cap holds back. `triage.capped` was written when
        the cap was found; it is not written again while there is still no room."""
        waiting = waiting_ids(session, self._deps, org_id=self._org)
        if self._capped and has_room_for_new(session, self._org, datetime.now(UTC)):
            self._capped = False
        if self._capped:
            counted = counted_messages(session, self._org)
            waiting = [m for m in waiting if m in counted]
        session.commit()
        return waiting

    def _failed(self, session: Session, message_id: uuid.UUID, exc: Exception) -> float:
        """`triage_message` has released the message and written its audit rows."""
        provider_wide = is_provider_wide(exc) or isinstance(exc, KnowledgeBaseError | OperationalError)
        self._health.failed(message_id, provider_wide=provider_wide)
        delay = backoff_delay(self._health.failures, retry_after_s(exc))
        self._resume_at = self._clock() + delay
        if self._health.outage and self._outage_since is None:
            backlog = len(waiting_ids(session, self._deps, org_id=self._org))
            self._record(session, "worker.outage_started", backlog=backlog, error=type(exc).__name__)
            self._outage_since = self._clock()
            self._log(f"outage started error={type(exc).__name__} backlog={backlog}; model calls paused")
        return delay

    def _succeeded(self, session: Session, message_id: uuid.UUID) -> None:
        give = self._health.succeeded(message_id)
        if self._outage_since is not None:
            backlog = len(waiting_ids(session, self._deps, org_id=self._org))
            seconds = int(self._clock() - self._outage_since)
            self._record(session, "worker.outage_ended", backlog=backlog, seconds=seconds)
            self._outage_since = None
            self._log(f"outage ended after {seconds}s backlog={backlog}")
        if give is not None:
            suspect, failures = give
            if give_up(session, suspect, org_id=self._org, actor=self._deps.actor, failures=failures):
                self._log(f"message {suspect} needs_human: it failed {failures} times")

    def _record(self, session: Session, action: str, **refs) -> None:
        record(
            session,
            actor=self._deps.actor,
            action=action,
            entity=f"org:{self._org}",
            refs={"org_id": self._org, **refs},
        )
        session.commit()
