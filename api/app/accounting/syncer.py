"""The worker's step that creates confirmed invoices in the accounting program (ADR 0048), for one org.

`tick` handles at most one invoice, so the other steps get their turn in between. The connection is
checked before an invoice is claimed. While it has ended, or the program asks to be left alone, the
whole step waits; a problem of one invoice holds up no other.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from app.db.org import bind_org
from app.domain.accounting import AccountingProblem, AccountingProvider, Receipt, Then
from app.domain.queue import backoff_delay
from app.services import invoices as service

LOOK_EVERY_S = 5.0
PAUSE_FIRST_S, PAUSE_CAP_S = 60.0, 900.0


class InvoiceSyncer:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: AccountingProvider,
        *,
        org_id: str,
        renew: str = "renew the connection",
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._org = org_id
        self._renew = renew  # what to do about an ended connection, for the log
        self._now = now
        self._clock = clock
        self._log = log
        self._failures = 0  # in a row, of the database
        self._pauses = 0  # in a row, of the connection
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
                self._log(f"invoices paused error={type(exc).__name__}; retrying")
            return self._pause(backoff_delay(self._failures))
        self._failures = 0
        return wait

    def _step(self) -> float:
        with self._session() as session:
            if not service.is_any_due(session, self._org, self._now()):
                return LOOK_EVERY_S
        try:
            self._provider.ready()
        except AccountingProblem as problem:
            return self._hold(problem)
        with self._session() as session:
            claim = service.claim_next(session, self._org, self._now())
        if claim is None:
            return 0.0
        started = time.monotonic()
        try:
            done = self._create(claim)
        except _Problem as exc:
            claim, problem = exc.claim, exc.problem
            with self._session() as session:
                outcome = service.fail(session, claim, problem, now=self._now(), latency_ms=_since(started))
            self._say(claim, outcome, problem.error.value)
            if problem.then is Then.PAUSE:
                return self._hold(problem)
            self._pauses = 0
            return self._pause(problem.wait_s) if problem.wait_s else 0.0
        self._pauses = 0
        if done is None:
            self._log(f"extraction {claim.extraction_id} changed, or its claim ran out; no invoice created")
            return 0.0
        claim, receipt, found = done
        with self._session() as session:
            outcome = service.finish(
                session, claim, receipt, found=found, now=self._now(), latency_ms=_since(started)
            )
        self._say(claim, outcome, "found" if found else "created")
        return 0.0

    def _create(self, claim: service.Claim) -> tuple[service.Claim, Receipt, bool] | None:
        """The calls for one invoice, with no session open during any. None: there is nothing to
        store. (claim, receipt, whether an earlier try had made it)."""
        try:
            with self._session() as session:
                unchanged = service.is_unchanged(session, claim)
            if claim.create_started_at is not None and claim.customer_id is not None:
                # Also if the extraction changed: what exists there must be known here.
                found = self._provider.find_invoice(claim.invoice, claim.customer_id, claim.create_started_at)
                if found is not None:
                    return claim, found, True
            if not unchanged:
                with self._session() as session:
                    service.cancel(session, claim)
                return None
            if claim.customer_id is None:
                customer_id = self._provider.customer(claim.invoice)
                with self._session() as session:
                    stored = service.store_customer(session, claim, customer_id)
                if stored is None:
                    return None
                claim = stored
            with self._session() as session:
                begun = service.begin_create(session, claim, self._now())
            if begun is None:
                return None
            claim = begun
            return claim, self._provider.create_invoice(claim.invoice, claim.customer_id), False
        except AccountingProblem as problem:
            raise _Problem(claim, problem) from None

    def _hold(self, problem: AccountingProblem) -> float:
        """Nothing can go out now. Said, shown and audited once, until an invoice got through."""
        if self._pauses == 0:
            with self._session() as session:
                service.note_pause(session, self._org, problem.error, self._now())
            todo = f"; {self._renew}" if problem.then is Then.PAUSE else ""
            self._log(f"invoices wait, no attempt is used up: {problem.error.value}{todo}")
        self._pauses += 1
        return self._pause(max(min(PAUSE_FIRST_S * 2 ** (self._pauses - 1), PAUSE_CAP_S), problem.wait_s))

    def _pause(self, seconds: float) -> float:
        self._resume_at = self._clock() + seconds
        return seconds

    def _say(self, claim: service.Claim, outcome: str | None, why: str) -> None:
        self._log(
            f"extraction {claim.extraction_id} invoice attempt={claim.attempt}"
            f" {outcome or 'not stored: the claim had run out'} ({why})"
        )

    def _session(self) -> Session:
        session = self._sessions()
        bind_org(session, self._org)
        return session


class _Problem(Exception):
    """A problem, with the claim as it was by then."""

    def __init__(self, claim: service.Claim, problem: AccountingProblem) -> None:
        super().__init__(problem.error.value)
        self.claim, self.problem = claim, problem


def _since(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
