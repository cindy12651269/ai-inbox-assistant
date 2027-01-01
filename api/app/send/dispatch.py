"""Sends what reviewers queued, once it is due (task 2.9, ADR 0035). Runs in the worker, for one org.

`tick` handles at most one reply. It decides nothing about consent: it hands the stored request to
`send_draft`, which runs every check again and claims in the reviewer's name.

What goes wrong before a claim is kept apart, so that one bad draft never stops the others:

- the mailbox does not answer (asked with a search for an id that no message has): the whole queue waits
- this draft fails (a lookup error, a conflict): this draft waits, the next one is tried
- it can never leave (hash mismatch, the reviewer is gone): the request ends, with an audit row

After a claim the request is gone, so nothing here can send twice: a failure, an unknown outcome and
a crash are settled as for any other send.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from app.db.org import bind_org, bind_user
from app.domain.consent import SendPolicy
from app.domain.mail import MailProvider
from app.domain.mailbox import require_mailbox
from app.domain.queue import backoff_delay
from app.domain.send_queue import SendRequest, reviewer_uuid
from app.domain.sending import MESSAGE_ID_DOMAIN
from app.send.queue import (
    HASH_MISMATCH,
    NOT_A_MEMBER,
    due_requests,
    live_request,
    sweep,
    void,
)
from app.send.service import SendRefused, send_draft
from app.services.automation import org_pause
from app.services.orgs import membership
from app.services.review import Conflict, NotFound, load_draft
from app.services.send_worker import BEAT_EVERY, beat

LOOK_EVERY_S = 5.0
# No draft has this Message-ID: looking for it only shows whether the mailbox answers.
PROBE_ID = f"<probe@{MESSAGE_ID_DOMAIN}>"


class Dispatcher:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: MailProvider,
        *,
        org_id: str,
        policy: SendPolicy | None = None,
        deadline_s: float | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._org = org_id
        self._policy = policy
        self._deadline_s = deadline_s
        self._now = now
        self._clock = clock
        self._log = log
        self._failures = 0  # in a row, of the mailbox or the database
        self._resume_at = clock()
        self._next_beat = clock()
        self._beat_failed = False
        # request id -> (failures, not before). In memory: a restart tries them all again.
        self._waiting: dict[uuid.UUID, tuple[int, float]] = {}

    def tick(self) -> float:
        """One step. Returns the seconds until there may be something to do: 0 to go on at once.
        Raises nothing but a crash (a BaseException).

        It also says once a minute that this worker is there, whatever holds the replies back, and
        never asks for a longer rest than until the next time."""
        self._beat()
        wait = self._work()
        return min(wait, max(self._next_beat - self._clock(), 0.0))

    def _beat(self) -> None:
        if self._clock() < self._next_beat:
            return
        wait = LOOK_EVERY_S  # soon again, if it fails or another worker said so a moment ago
        try:
            with self._session() as session:
                if beat(session, self._org, self._now()):
                    wait = BEAT_EVERY.total_seconds()
            self._beat_failed = False
        except Exception as exc:  # the page is then wrong about this worker; the replies still leave
            if not self._beat_failed:
                self._log(f"send worker heartbeat failing error={type(exc).__name__}; retrying")
            self._beat_failed = True
        self._next_beat = self._clock() + wait

    def _work(self) -> float:
        paused = self._resume_at - self._clock()
        if paused > 0:
            return paused
        try:
            wait = self._step()
        except Exception as exc:
            self._failures += 1
            if self._failures == 1:
                self._log(f"queued sends paused error={type(exc).__name__}; retrying")
            wait = backoff_delay(self._failures)
            self._resume_at = self._clock() + wait
        return wait

    def _step(self) -> float:
        with self._session() as session:
            sweep(session, self._org, self._now())
            # While the org is paused, requests stay where they are and only expire (ADR 0039).
            if org_pause(session, self._org).paused:
                return LOOK_EVERY_S
            due = due_requests(session, self._org, self._now())
        if not due:
            self._failures = 0
            self._waiting.clear()
            return LOOK_EVERY_S
        # The network, so with no session open. The identity is asked once and then remembered.
        mailbox = require_mailbox(self._provider.mailbox)
        with self._session() as session:
            due = due_requests(session, self._org, self._now(), mailbox)
        self._waiting = {r: w for r, w in self._waiting.items() if r in {request for _, request in due}}
        ready = [item for item in due if self._ready_at(item[1]) <= self._clock()]
        if not ready:
            soonest = min((self._ready_at(r) - self._clock() for _, r in due), default=LOOK_EVERY_S)
            return min(soonest, LOOK_EVERY_S)
        self._provider.find_sent(PROBE_ID)
        if self._failures:
            self._failures = 0
            self._log("queued sends working again")
        self._dispatch(*ready[0])
        return 0.0

    def _session(self) -> Session:
        """A new one for each use: who it is bound to never carries over to the next draft."""
        session = self._sessions()
        bind_org(session, self._org)
        return session

    def _ready_at(self, request_id: uuid.UUID) -> float:
        return self._waiting.get(request_id, (0, 0.0))[1]

    def _dispatch(self, draft_id: uuid.UUID, request_id: uuid.UUID) -> None:
        try:
            with self._session() as session:
                outcome = self._send(session, draft_id, request_id)
        except Exception as exc:
            failures = self._waiting.get(request_id, (0, 0.0))[0] + 1
            self._waiting[request_id] = (failures, self._clock() + backoff_delay(failures))
            if failures == 1:
                self._log(f"queued send draft={draft_id} error={type(exc).__name__}; retrying later")
            return
        self._waiting.pop(request_id, None)
        self._log(f"queued send draft={draft_id} {outcome}")

    def _send(self, session: Session, draft_id: uuid.UUID, request_id: uuid.UUID) -> str:
        try:
            draft = load_draft(session, self._org, draft_id)
        except NotFound:
            return "gone"
        request = live_request(draft)
        if request is None or request.id != request_id:
            return "not queued any more"
        if not self._is_member(session, request):
            void(session, draft, request, NOT_A_MEMBER)
            return NOT_A_MEMBER
        try:
            result = send_draft(
                session,
                self._provider,
                org_id=self._org,
                draft_id=draft_id,
                reviewer=request.requested_by,
                expected_version=request.version,
                now=self._now(),
                policy=self._policy,
                deadline_s=self._deadline_s,
                request=request,
            )
        except SendRefused as exc:
            if exc.reason != HASH_MISMATCH:
                raise  # the mailbox changed under us: wait
            void(session, draft, request, HASH_MISMATCH)
            return HASH_MISMATCH
        except Conflict:
            session.rollback()
            now_queued = live_request(load_draft(session, self._org, draft_id))
            if now_queued is not None and now_queued.id == request_id:
                raise  # still queued: an earlier provider call may be running
            return "not queued any more"
        return result.outcome

    def _is_member(self, session: Session, request: SendRequest) -> bool:
        """Whether the person who asked still belongs to this org. A sign-in is the only identity
        there is, on a local machine too (ADR 0025), so nobody is let through without a row."""
        user_id = reviewer_uuid(request.requested_by)
        if user_id is None:
            return False
        bind_user(session, user_id)
        member = membership(session, user_id)
        return member is not None and member.org_id == self._org
