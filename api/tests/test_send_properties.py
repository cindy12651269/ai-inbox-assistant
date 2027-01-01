"""Property-based test of the review and send layer (ADR 0007).

Hypothesis runs random sequences of approve / edit / reject / send (and retry) / reconcile /
resolve / cancel / dispatch of queued sends / consent changes / pauses, resumes and opt-outs / clock
moves / provider failures and crashes / body tampering against one org with two drafts to the same
contact. After every step it checks:

(A) Every message the provider accepted belongs to a draft a reviewer approved (or edited), was
    claimed by a reviewer, and its body hashes to the approved hash.
(B) The provider accepted at most one message per draft.
(C) No message left while the contact lacked email consent, had opted out, was in quiet hours or
    over the frequency limit. A deferral never sends and never yields `send_failed`.
(E) The dispatcher sends only what a reviewer's press queued, that was not cancelled or replaced, and
    before it expired. No request survives a change of the draft for long enough to be sent.
(F) Nothing leaves while the org or the contact is paused, and no press of Send is queued then.

The fake provider's search index lags by a random amount below the send lease: the assumption
under which `resolve-send(not_sent)` is safe (ADR 0007).
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
from sqlalchemy import select, update

from app.db.base import Base
from app.db.models import AuditLog, Contact, DraftRecord, Member, Org
from app.db.session import make_sessionmaker
from app.domain.consent import SendPolicy
from app.domain.drafts import body_hash
from app.domain.guardrail import check_draft
from app.domain.mail import OutboundMessage
from app.domain.send_queue import EXPIRY
from app.domain.triage import Category
from app.mail.fake import FAILURE_MODES, FakeMailProvider, SimulatedCrash
from app.send import queue as send_queue
from app.send import service as send
from app.send.dispatch import Dispatcher
from app.services import automation, review
from tests.conftest import _sqlite_engine, new_session
from tests.factories import ORG, SENDER, add_draft

ANA = uuid.UUID("e2e0a11c-0000-4000-8000-00000000000a")
REVIEWER = f"reviewer:{ANA}"
START = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
LEASE = timedelta(minutes=10)
POLICY = SendPolicy()  # quiet 21:00-08:00, at most 2 sends per 7 days
TEXTS = ("Noted, thank you.", "We will refund $250 by Friday.", "Please call 415-555-0134.")
# Biased choices: mostly acknowledge, mostly consent, mostly short clock moves, so runs reach the
# deep send states (unknown, resolve, retry) instead of stopping at a refused approval.
ACK = st.sampled_from([True, True, True, False])
CONSENT = st.sampled_from([(True, False)] * 4 + [(False, False), (True, True)])
MINUTES = st.sampled_from([0, 1, 4, 11, 30, 120, 720])
EXPECTED = (review.Conflict, review.NotFound, review.AcknowledgementRequired, review.InvalidInput)


@dataclass(frozen=True)
class Capture:
    message: OutboundMessage
    at: datetime
    consent: bool
    opted_out: bool
    paused: bool


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _quiet(at: datetime) -> bool:
    t = at.astimezone(UTC).time()
    return t >= POLICY.quiet_start or t < POLICY.quiet_end


class SendMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.engine = _sqlite_engine()
        Base.metadata.create_all(self.engine)
        self.clock = Clock(START)
        self.provider = FakeMailProvider(messages=[], clock=self.clock)
        self.provider.on_send = self._capture
        self.consent, self.opted_out = True, False
        self.org_paused = self.contact_paused = False
        self.other_mailbox_sends = 0
        self.captures: list[Capture] = []
        self.wanted: dict = {}  # draft id -> expiry of the request that counts
        self.dispatching = False
        self.unasked = 0
        self.dispatcher = Dispatcher(
            make_sessionmaker(self.engine),
            self.provider,
            org_id=ORG,
            policy=POLICY,
            now=self.clock,
            clock=lambda: self.clock.now.timestamp(),
            log=lambda _line: None,
        )
        with new_session(self.engine) as s:
            s.add(Org(org_id=ORG, name="Acme"))
            s.flush()
            s.add(Member(user_id=ANA, org_id=ORG, role="reviewer"))
            self.ids = [
                add_draft(s).id,
                add_draft(s, body="We will call you tomorrow.", flags=["commitment"]).id,
            ]

    def teardown(self) -> None:
        self.engine.dispose()

    @initialize(lag_s=st.integers(0, int(LEASE.total_seconds()) - 1))
    def set_search_lag(self, lag_s: int) -> None:
        self.provider.search_lag = timedelta(seconds=lag_s)

    # --- helpers -------------------------------------------------------------------------------

    def _capture(self, message: OutboundMessage) -> None:
        self.other_mailbox_sends += self.provider.mailbox != FakeMailProvider.mailbox
        if self.dispatching:
            wanted = self.wanted.pop(self._draft_of(message), None)
            self.unasked += wanted is None or self.clock.now >= wanted
        paused = self.org_paused or self.contact_paused
        self.captures.append(Capture(message, self.clock.now, self.consent, self.opted_out, paused))

    def _draft(self, s, i: int) -> DraftRecord:
        return s.scalar(
            select(DraftRecord).where(DraftRecord.id == self.ids[i]).execution_options(populate_existing=True)
        )

    def _run(self, fn) -> None:
        with new_session(self.engine) as s:
            try:
                fn(s)
            except EXPECTED:
                s.rollback()
            except SimulatedCrash:
                s.rollback()  # the process "died" after the provider accepted the message

    # --- review --------------------------------------------------------------------------------

    @rule(i=st.integers(0, 1), ack=ACK)
    def approve(self, i: int, ack: bool) -> None:
        def go(s):
            d = self._draft(s, i)
            review.approve(
                s,
                org_id=ORG,
                draft_id=d.id,
                reviewer=REVIEWER,
                expected_version=d.version,
                acknowledged_flags=d.guardrail_flags if ack else [],
                now=self.clock.now,
            )

        self._run(go)

    @rule(i=st.integers(0, 1), text=st.sampled_from(TEXTS), ack=ACK)
    def edit(self, i: int, text: str, ack: bool) -> None:
        def go(s):
            d = self._draft(s, i)
            flags = check_draft(text, ["kb-1"], ["kb-1"], category=Category.OTHER).flags
            review.edit_and_approve(
                s,
                org_id=ORG,
                draft_id=d.id,
                reviewer=REVIEWER,
                expected_version=d.version,
                body=text,
                acknowledged_flags=[f.value for f in flags] if ack else [],
                now=self.clock.now,
            )

        self._run(go)

    @rule(i=st.integers(0, 1))
    def reject(self, i: int) -> None:
        def go(s):
            d = self._draft(s, i)
            review.reject(
                s,
                org_id=ORG,
                draft_id=d.id,
                reviewer=REVIEWER,
                expected_version=d.version,
                reason="not needed",
                now=self.clock.now,
            )

        self._run(go)

    # --- send ----------------------------------------------------------------------------------

    @rule(i=st.integers(0, 1), stale=st.sampled_from([False, False, False, True]))
    def send(self, i: int, stale: bool) -> None:
        self._send(i, stale)

    # The same action under more names: rules are drawn uniformly, so this makes sends (and
    # retries right after a failure) more frequent.
    @rule(i=st.integers(0, 1))
    def send_again(self, i: int) -> None:
        self._send(i, False)

    @rule(i=st.integers(0, 1))
    def retry_send(self, i: int) -> None:
        self._send(i, False)

    def _send(self, i: int, stale: bool) -> None:
        before = len(self.captures)

        def go(s):
            d = self._draft(s, i)
            status_before = d.status
            result = send.send_draft(
                s,
                self.provider,
                org_id=ORG,
                draft_id=d.id,
                reviewer=REVIEWER,
                expected_version=d.version - 1 if stale else d.version,
                now=self.clock.now,
                policy=POLICY,
            )
            if result.outcome == send.PAUSED:
                # A request that waited before still does; this press made none.
                assert self.org_paused or self.contact_paused
                assert self._draft(s, i).status == status_before and len(self.captures) == before
            if result.outcome in (send.QUEUED, send.BLOCKED):
                assert not (self.org_paused or self.contact_paused)
                # Blocked or queued: nothing sent, status untouched (so never newly send_failed).
                assert self._draft(s, i).status == status_before
                assert len(self.captures) == before
                self.wanted.pop(self.ids[i], None)
                if result.outcome == send.QUEUED:
                    self.wanted[self.ids[i]] = result.retry_at + EXPIRY
            assert not (stale and len(self.captures) > before)

        self._run(go)

    @rule(i=st.integers(0, 1))
    def cancel(self, i: int) -> None:
        def go(s):
            request_id = self._draft(s, i).send_request_id or uuid.uuid4()
            send_queue.cancel(s, org_id=ORG, draft_id=self.ids[i], request_id=request_id, reviewer=REVIEWER)
            self.wanted.pop(self.ids[i], None)

        self._run(go)

    @rule()
    def dispatch(self) -> None:
        self.dispatching = True
        try:
            self.dispatcher.tick()
        except SimulatedCrash:
            pass  # the worker "died" after the provider accepted the message
        finally:
            self.dispatching = False

    @rule(i=st.integers(0, 1), late=st.sampled_from([0, 0, 0, 30 * 60]), cancelled=st.booleans())
    def overnight(self, i: int, late: int, cancelled: bool) -> None:
        """Approved and sent at night, then the worker comes by in the morning, or too late."""
        self.approve(i, True)
        minutes = (22 - self.clock.now.hour) % 24 * 60
        self.advance_clock(minutes)
        self._send(i, False)
        if cancelled:
            self.cancel(i)
        self.advance_clock(10 * 60 + 60 + late)
        self.dispatch()

    @rule(i=st.integers(0, 1))
    def claimed_by_old_code(self, i: int) -> None:
        """Code from before migration 0016 moves the draft on and leaves the request where it is."""
        with new_session(self.engine) as s:
            s.execute(
                update(DraftRecord)
                .where(DraftRecord.id == self.ids[i], DraftRecord.send_request_id.is_not(None))
                .values(version=DraftRecord.version + 1)
            )
            s.commit()

    @rule(i=st.integers(0, 1))
    def reconcile(self, i: int) -> None:
        def go(s):
            send.reconcile(
                s,
                self.provider,
                org_id=ORG,
                draft_id=self.ids[i],
                actor=send.SYSTEM_RECONCILE,
                now=self.clock.now,
                lease=LEASE,
            )

        self._run(go)

    @rule(i=st.integers(0, 1), outcome=st.sampled_from(["sent", "not_sent"]))
    def resolve(self, i: int, outcome: str) -> None:
        def go(s):
            d = self._draft(s, i)
            send.resolve_send(
                s,
                self.provider,
                org_id=ORG,
                draft_id=d.id,
                reviewer=REVIEWER,
                expected_version=d.version,
                outcome=outcome,
                now=self.clock.now,
                lease=LEASE,
            )

        self._run(go)

    # --- environment ---------------------------------------------------------------------------

    @rule(mode=st.sampled_from(FAILURE_MODES))
    def arm_provider_failure(self, mode: str) -> None:
        self.provider.fail_next = mode

    @rule(mode=st.sampled_from(FAILURE_MODES))
    def arm_provider_failure_again(self, mode: str) -> None:
        self.provider.fail_next = mode

    @rule(
        i=st.integers(0, 1),
        mode=st.sampled_from(FAILURE_MODES),
        wait=MINUTES,
        reconcile_first=st.booleans(),
        outcome=st.sampled_from(["sent", "not_sent"]),
    )
    def incident(self, i: int, mode: str, wait: int, reconcile_first: bool, outcome: str) -> None:
        """A whole incident in one step, so runs reach it often: the provider fails or the process
        dies mid-send, time passes, someone reconciles (or not), a human resolves, and a reviewer
        sends again. Each part goes through the same public functions as the single rules."""
        self.approve(i, True)
        self.provider.fail_next = mode
        self._send(i, False)
        self.advance_clock(wait)
        if reconcile_first:
            self.reconcile(i)
        self.resolve(i, outcome)
        self._send(i, False)

    @rule(state=CONSENT)
    def set_consent(self, state: tuple[bool, bool]) -> None:
        consent, opted_out = state
        self.consent, self.opted_out = consent, opted_out
        with new_session(self.engine) as s:
            s.execute(
                update(Contact)
                .where(Contact.org_id == ORG, Contact.email == SENDER)
                .values(consents=["email"] if consent else [], opted_out=opted_out)
            )
            s.commit()

    @rule(paused=st.sampled_from([True, False, False]))
    def pause_or_resume_the_org(self, paused: bool) -> None:
        with new_session(self.engine) as s:
            automation.set_org_pause(
                s,
                org_id=ORG,
                paused=paused,
                expected_version=automation.org_pause(s, ORG).version,
                actor=REVIEWER,
                now=self.clock.now,
            )
        self.org_paused = paused

    @rule(paused=st.sampled_from([True, False, False]), i=st.integers(0, 1))
    def pause_or_resume_the_contact(self, paused: bool, i: int) -> None:
        with new_session(self.engine) as s:
            message_id = self._draft(s, i).message_id
            automation.set_contact_pause(
                s, org_id=ORG, message_id=message_id, paused=paused, actor=REVIEWER, now=self.clock.now
            )
        self.contact_paused = paused

    @rule(i=st.integers(0, 1))
    def opt_out(self, i: int) -> None:
        """As a reviewer does it. Only `set_consent`, behind the app's back, takes it back here."""
        with new_session(self.engine) as s:
            message_id = self._draft(s, i).message_id
            automation.opt_out(s, org_id=ORG, message_id=message_id, actor=REVIEWER, now=self.clock.now)
            assert all(self._draft(s, n).send_request_id is None for n in (0, 1)) or self.opted_out
        if not self.opted_out:
            self.wanted.clear()
        self.opted_out = True

    @rule(i=st.integers(0, 1))
    def queued_then_paused(self, i: int) -> None:
        """Queued at night, paused in the morning, resumed an hour later: a run reaches it often."""
        self.pause_or_resume_the_org(False)
        self.overnight_queue(i)
        self.pause_or_resume_the_org(True)
        self.dispatch()
        self.advance_clock(60)
        self.pause_or_resume_the_org(False)
        self.dispatch()

    def overnight_queue(self, i: int) -> None:
        self.approve(i, True)
        self.advance_clock((22 - self.clock.now.hour) % 24 * 60)
        self._send(i, False)
        self.advance_clock(11 * 60)

    @rule(other=st.booleans())
    def switch_mailbox(self, other: bool) -> None:
        """The operator points the app at another account, or back (the drafts came from `fake`)."""
        self.provider.mailbox = "imap:0123456789abcdef" if other else FakeMailProvider.mailbox

    @rule(minutes=MINUTES)
    def advance_clock(self, minutes: int) -> None:
        self.clock.now += timedelta(minutes=minutes)

    @rule(i=st.integers(0, 1))
    def tamper_body(self, i: int) -> None:
        """A bug or an attacker changes the body after approval, bypassing the review service."""
        with new_session(self.engine) as s:
            s.execute(
                update(DraftRecord)
                .where(
                    DraftRecord.id == self.ids[i],
                    DraftRecord.status.in_(["approved", "edited", "send_failed"]),
                )
                .values(body="Tampered text.")
            )
            s.commit()

    # --- invariants ----------------------------------------------------------------------------

    def _draft_of(self, message: OutboundMessage):
        [match] = [d for d in self.ids if message.message_id == f"<draft-{d}@ai-inbox.invalid>"]
        return match

    @invariant()
    def a_only_human_approved_content_leaves(self) -> None:
        with new_session(self.engine) as s:
            for c in self.captures:
                draft_id = self._draft_of(c.message)
                d = s.get(DraftRecord, draft_id)
                assert d.approved_body_hash == body_hash(c.message.body)
                rows = s.scalars(select(AuditLog).where(AuditLog.entity == f"draft:{draft_id}")).all()
                actions = {(r.action, r.actor) for r in rows}
                assert ("draft.approve", REVIEWER) in actions or ("draft.edit", REVIEWER) in actions
                assert ("send.claim", REVIEWER) in actions
                assert d.status not in ("pending", "rejected")

    @invariant()
    def d_nothing_leaves_through_another_mailbox(self) -> None:
        assert self.other_mailbox_sends == 0

    @invariant()
    def e_the_dispatcher_sends_only_what_was_asked_for(self) -> None:
        assert self.unasked == 0

    @invariant()
    def f_nothing_leaves_while_paused(self) -> None:
        assert not any(c.paused for c in self.captures)

    @invariant()
    def b_at_most_one_send_per_draft(self) -> None:
        counts = Counter(self._draft_of(c.message) for c in self.captures)
        assert all(n <= 1 for n in counts.values()), counts

    @invariant()
    def c_consent_quiet_hours_and_frequency_respected(self) -> None:
        for k, c in enumerate(self.captures):
            assert c.consent and not c.opted_out
            assert not _quiet(c.at)
            earlier = [p for p in self.captures[:k] if p.at > c.at - POLICY.window]
            assert len(earlier) < POLICY.max_sends


# max_examples comes from the active profile (tests/conftest.py: dev 25, ci 100).
SendMachine.TestCase.settings = settings(
    stateful_step_count=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
TestSendMachine = SendMachine.TestCase
