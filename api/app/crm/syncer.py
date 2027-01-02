"""The worker's step that tells the CRM about approved replies (task 2.13, ADR 0046), for one org.

`tick` handles at most one draft, so triage, queued replies and the webhook get their turn in between.
It stops at the first call that fails. Each finished step is stored at once, and each step that could
be doubled is marked before it begins, so that a later attempt goes on from there and looks first.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.db.org import bind_org
from app.domain.crm import (
    CONTACT,
    INTERACTION,
    MAX_RETRY_AFTER,
    WORK_FOR_S,
    CrmError,
    CrmProblem,
    CRMProvider,
    CrmTask,
    task_step,
)
from app.domain.queue import backoff_delay
from app.services.crm_sync import Claim, Work, claim_next, finish, hand_back, save_step, work_or_skip

LOOK_EVERY_S = 5.0
LIMITED = (429, 477)  # the whole account is to wait, not one draft
LIMIT_PAUSE = timedelta(seconds=10)  # without a Retry-After: the window of HubSpot's limit


class _ClaimLost(Exception):
    pass


class Syncer:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        crm: CRMProvider,
        *,
        org_id: str,
        link_base: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self._sessions = sessions
        self._crm = crm
        self._org = org_id
        self._link_base = link_base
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
                self._log(f"CRM sync paused error={type(exc).__name__}; retrying")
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
            work = work_or_skip(session, claim, link_base=self._link_base)
        if work is None:
            self._log(f"draft {claim.draft_id} CRM: nothing to sync")
            return 0.0
        started = self._clock()
        error = None
        try:
            done = self._sync(claim, work, started)
        except _ClaimLost:
            self._log(f"draft {claim.draft_id} CRM: the claim had run out")
            return 0.0
        except CrmError as exc:
            done, error = False, exc
        latency_ms = int((self._clock() - started) * 1000)
        if error is None and not done:
            with self._session() as session:
                hand_back(session, claim, now=self._now(), latency_ms=latency_ms)
            return 0.0
        with self._session() as session:
            outcome = finish(session, claim, error, now=self._now(), latency_ms=latency_ms)
        why = f" ({error.http_status or error.problem})" if error else ""
        self._log(
            f"draft {claim.draft_id} CRM attempt={claim.attempt}"
            f" {outcome or 'not stored: the claim had run out'}{why}"
        )
        if error is not None and error.http_status in LIMITED:
            pause = min(error.retry_after or LIMIT_PAUSE, MAX_RETRY_AFTER).total_seconds()
            self._resume_at = self._clock() + pause
            return pause
        return 0.0

    def _sync(self, claim: Claim, work: Work, started: float) -> bool:
        """Do the steps that are left, with no session open during a call. False: time is up."""
        contact_id = claim.steps.get(CONTACT)
        if contact_id is None:
            contact_id = self._crm_call(lambda: self._crm.upsert_contact(work.contact))
            self._save(claim, CONTACT, contact_id)

        def interaction(look: bool) -> str:
            return self._crm.log_interaction(contact_id, work.interaction, look_first=look)

        def add(task: CrmTask) -> Callable[[bool], str]:
            return lambda look: self._crm.create_task(contact_id, task, look_first=look)

        todo = [(INTERACTION, interaction), *((task_step(i), add(task)) for i, task in work.tasks)]
        for step, call in todo:
            if claim.steps.get(step) is not None:
                continue
            if self._clock() - started > WORK_FOR_S:
                return False
            look = step in claim.steps  # begun before, and we never learned what came of it
            if not look:
                self._save(claim, step, None)
            self._save(claim, step, self._crm_call(lambda call=call, look=look: call(look)))
        return True

    @staticmethod
    def _crm_call(call: Callable[[], str]) -> str:
        try:
            return call()
        except CrmError:
            raise
        except Exception:  # a fault of ours: its words could hold an address
            raise CrmError(problem=CrmProblem.UNEXPECTED) from None

    def _save(self, claim: Claim, step: str, external_id: str | None) -> None:
        with self._session() as session:
            if not save_step(session, claim, step, external_id):
                raise _ClaimLost

    def _session(self) -> Session:
        session = self._sessions()
        bind_org(session, self._org)
        return session
