"""Queued sends (task 2.9, ADR 0035): the request, the dispatcher and what ends a request.

On Postgres the app connects as inbox_app, under row level security."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.cli import worker as cli
from app.config import Settings
from app.db.models import SEND_REQUEST_COLUMNS, Contact, DraftRecord, Member, Message, Org
from app.db.org import USER_KEY, bind_org
from app.domain.consent import SendPolicy
from app.domain.send_queue import EXPIRY, OVERDUE, queue_state
from app.mail.fake import FakeMailProvider, SimulatedCrash
from app.send import dispatch as dispatch_module
from app.send import queue as send_queue
from app.send import service as send
from app.send.dispatch import LOOK_EVERY_S, PROBE_ID, Dispatcher
from app.services import review
from tests.factories import NOW, ORG, OTHER_ORG, SENDER, add_contact, add_draft, audit_rows, reload
from tests.test_worker import Run, _seed, _statuses

ANA = uuid.UUID("e2e0a11c-0000-4000-8000-00000000000a")
BEN = uuid.UUID("e2e0b0b0-0000-4000-8000-00000000000b")
REVIEWER, OTHER_REVIEWER = f"reviewer:{ANA}", f"reviewer:{BEN}"
NIGHT = NOW.replace(hour=22)
MORNING = (NIGHT + timedelta(days=1)).replace(hour=8)
ONE_A_WEEK = SendPolicy(max_sends=1)


class Mailbox(FakeMailProvider):
    """Counts what it is asked, and can fail to answer: for one draft, or altogether."""

    def __init__(self) -> None:
        super().__init__(messages=[])
        self.down = False
        self.unreadable: set[str] = set()
        self.lookups: list[str] = []

    def find_sent(self, message_id: str) -> str | None:
        self.lookups.append(message_id)
        if self.down or message_id in self.unreadable:
            raise ConnectionError("no answer")
        return super().find_sent(message_id)


class Box:
    """One org with two reviewers, a mailbox, and a dispatcher whose clocks the test moves."""

    def __init__(self, app, owner) -> None:
        self.app, self.owner = app, owner
        self.mailbox = Mailbox()
        self.now, self.clock = NIGHT, 1000.0
        self.mailbox.clock = lambda: self.now
        self.lines: list[str] = []
        with self.session(owner) as s:
            s.add(Org(org_id=ORG, name="Acme"))
            s.add(Org(org_id=OTHER_ORG, name="Globex"))
            s.flush()
            s.add_all([Member(user_id=u, org_id=ORG, role="reviewer") for u in (ANA, BEN)])
            s.commit()

    def session(self, factory=None):
        s = (factory or self.app)()
        bind_org(s, ORG)
        return s

    def dispatcher(self, **kw) -> Dispatcher:
        return Dispatcher(
            self.app,
            self.mailbox,
            org_id=ORG,
            now=lambda: self.now,
            clock=lambda: self.clock,
            log=self.lines.append,
            **kw,
        )

    def draft(self, *, approve: bool = True, **kw) -> uuid.UUID:
        with self.session(self.owner) as s:
            draft = add_draft(s, **kw)
            if approve:
                review.approve(
                    s,
                    org_id=ORG,
                    draft_id=draft.id,
                    reviewer=REVIEWER,
                    expected_version=1,
                    acknowledged_flags=[],
                    now=NOW,
                )
            return draft.id

    def press(self, draft_id, *, reviewer=REVIEWER, policy=None) -> send.SendResult:
        """A reviewer presses Send, now."""
        with self.session() as s:
            return send.send_draft(
                s,
                self.mailbox,
                org_id=ORG,
                draft_id=draft_id,
                reviewer=reviewer,
                expected_version=reload(s, draft_id).version,
                now=self.now,
                policy=policy,
            )

    def queued(self, **kw) -> uuid.UUID:
        draft_id = self.draft(**kw)
        assert self.press(draft_id).outcome == "queued"
        return draft_id

    def cancel(self, draft_id, request_id=None) -> DraftRecord:
        with self.session() as s:
            wanted = request_id or reload(s, draft_id).send_request_id
            return send_queue.cancel(
                s, org_id=ORG, draft_id=draft_id, request_id=wanted, reviewer=OTHER_REVIEWER
            )

    def get(self, draft_id) -> DraftRecord:
        with self.session(self.owner) as s:
            return reload(s, draft_id)

    def set(self, statement) -> None:
        """A change made behind the app's back, by the owner of the database."""
        with self.session(self.owner) as s:
            s.execute(statement)
            s.commit()

    def rows(self, action: str) -> list:
        with self.session(self.owner) as s:
            return audit_rows(s, action)

    def is_queued(self, draft_id) -> bool:
        draft = self.get(draft_id)
        values = [getattr(draft, c) for c in SEND_REQUEST_COLUMNS]
        assert all(v is None for v in values) or None not in values
        return values[0] is not None


@pytest.fixture
def box(app_db):
    return Box(*app_db)


def of(draft_id):
    return update(DraftRecord).where(DraftRecord.id == draft_id)


# --- who and what makes a request -----------------------------------------------------------


def test_a_send_in_quiet_hours_is_queued_with_who_what_and_until_when(box):
    draft_id = box.draft()
    result = box.press(draft_id)
    assert (result.outcome, result.reason, result.retry_at) == ("queued", "quiet_hours", MORNING)
    draft = box.get(draft_id)
    request = send_queue.live_request(draft)
    assert (request.requested_by, request.requested_at) == (REVIEWER, NIGHT)
    assert (request.version, request.body_hash) == (draft.version, draft.approved_body_hash)
    assert request.expires_at == MORNING + EXPIRY and draft.status == "approved"
    [row] = box.rows("send.queued")
    assert row.actor == REVIEWER and row.payload["request_id"] == str(request.id)
    assert SENDER not in str(row.payload)


def test_an_approval_and_an_old_deferral_never_leave(box):
    approved, old = box.draft(), box.draft()
    box.set(of(old).values(send_not_before=NIGHT))  # as the code before the queue left it
    box.now = MORNING
    dispatcher = box.dispatcher()
    assert [dispatcher.tick() for _ in range(3)] == [LOOK_EVERY_S] * 3
    assert box.mailbox.sent == [] and box.mailbox.lookups == []
    assert box.get(approved).status == box.get(old).status == "approved"


def test_the_queue_state_says_when_nobody_came(box):
    until = MORNING + EXPIRY
    assert queue_state(MORNING, until, NIGHT) == "queued"
    assert queue_state(MORNING, until, MORNING + OVERDUE - timedelta(seconds=1)) == "queued"
    assert queue_state(MORNING, until, MORNING + OVERDUE) == "overdue"
    assert queue_state(MORNING, until, until) == "expired"


# --- dispatch -------------------------------------------------------------------------------


def test_a_due_request_is_sent_in_the_name_of_the_reviewer_and_says_who_carried_it(box):
    draft_id = box.queued()
    dispatcher = box.dispatcher()
    assert dispatcher.tick() == LOOK_EVERY_S and box.mailbox.sent == []  # not due yet
    box.now = MORNING
    assert dispatcher.tick() == 0.0
    assert len(box.mailbox.sent) == 1 and box.get(draft_id).status == "sent"
    assert not box.is_queued(draft_id)
    [claim] = box.rows("send.claim")
    assert claim.actor == REVIEWER and claim.payload["dispatched_by"] == "worker"
    assert claim.payload["requested_by"] == str(ANA) and claim.payload["request_id"]
    assert dispatcher.tick() == LOOK_EVERY_S and len(box.mailbox.sent) == 1


def test_a_system_actor_still_cannot_send(box):
    draft_id = box.queued()
    box.now = MORNING
    with pytest.raises(review.Conflict, match="only a reviewer"):
        box.press(draft_id, reviewer=send_queue.SYSTEM_DISPATCH)
    with box.session() as s, pytest.raises(ValueError, match="who asked"):
        draft = reload(s, draft_id)
        send.send_draft(
            s,
            box.mailbox,
            org_id=ORG,
            draft_id=draft_id,
            reviewer=OTHER_REVIEWER,
            expected_version=draft.version,
            now=box.now,
            request=send_queue.live_request(draft),
        )
    assert box.mailbox.sent == [] and box.is_queued(draft_id)


def test_a_request_deferred_again_waits_for_the_new_time(box):
    draft_id = box.queued()
    box.set(update(Contact).values(timezone="America/New_York"))  # 08:00 UTC is 03:00 there
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == [] and box.is_queued(draft_id)
    [row] = box.rows("send.deferred")
    assert row.actor == send_queue.SYSTEM_DISPATCH and row.payload["requested_by"] == str(ANA)
    box.now = MORNING.replace(hour=13)
    box.dispatcher().tick()
    assert box.get(draft_id).status == "sent"


def test_a_request_deferred_past_its_expiry_goes_back_to_the_reviewer_at_once(box):
    first, second = box.queued(), box.queued()
    box.now = MORNING
    dispatcher = box.dispatcher(policy=ONE_A_WEEK)
    dispatcher.tick(), dispatcher.tick()
    assert sorted([box.get(first).status, box.get(second).status]) == ["approved", "sent"]
    assert not box.is_queued(first) and not box.is_queued(second)
    [row] = box.rows("send.expired")
    assert row.payload["reason"] == "frequency_limit" and len(box.mailbox.sent) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"consents": []}, "no_consent_email"),
        ({"opted_out": True}, "opted_out"),
        ({"timezone": "Mars/Olympus"}, "invalid_timezone"),
    ],
)
def test_a_request_without_consent_when_due_is_blocked_and_leaves_the_queue(box, change, reason):
    draft_id = box.queued()
    box.set(update(Contact).values(**change))
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    [row] = box.rows("send.blocked")
    assert (row.payload["reason"], row.actor) == (reason, send_queue.SYSTEM_DISPATCH)
    assert box.get(draft_id).status == "approved"


def test_an_expired_request_is_never_sent(box):
    draft_id = box.queued()
    box.now = MORNING + EXPIRY
    assert box.dispatcher().tick() == LOOK_EVERY_S
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    [row] = box.rows("send.expired")
    assert row.actor == send_queue.SYSTEM_DISPATCH and row.payload["reason"] == "expired"


@pytest.mark.parametrize("mode", ["rejected", "timeout_not_sent", "timeout_after_send"])
def test_a_failed_or_unknown_send_is_never_tried_again(box, mode):
    draft_id = box.queued()
    box.now, box.mailbox.fail_next = MORNING, mode
    dispatcher = box.dispatcher()
    for _ in range(4):
        dispatcher.tick()
        box.clock += 1000
    draft = box.get(draft_id)
    assert draft.status == ("send_failed" if mode == "rejected" else "send_unknown")
    assert draft.send_attempts == 1 and not box.is_queued(draft_id)


def test_a_reply_to_mail_of_another_mailbox_waits(box):
    draft_id = box.queued()
    box.set(update(Message).values(provider="imap:0123456789abcdef"))
    box.now = MORNING
    assert box.dispatcher().tick() == LOOK_EVERY_S
    assert box.mailbox.sent == [] and box.is_queued(draft_id) and box.rows("send.refused") == []


# --- change 2: whoever commits first wins ---------------------------------------------------


def cancelled(box, draft_id):
    box.cancel(draft_id)


def asked_again(box, draft_id):
    """What another reviewer's press writes, whatever the contact is like by now."""
    box.set(of(draft_id).values(send_request_id=uuid.uuid4(), send_requested_by=OTHER_REVIEWER))


def the_draft_was_claimed_by_old_code(box, draft_id):
    box.set(of(draft_id).values(status="sending", version=DraftRecord.version + 1))


@pytest.mark.parametrize("first", [cancelled, asked_again, the_draft_was_claimed_by_old_code])
@pytest.mark.parametrize(
    "contact", [{"timezone": "America/New_York"}, {"opted_out": True}, {}], ids=["defer", "block", "claim"]
)
def test_what_commits_after_the_dispatchers_read_and_before_its_write_stands(
    box, monkeypatch, first, contact
):
    draft_id = box.queued()
    box.set(update(Contact).values(**contact, updated_at=NOW))
    box.now = MORNING
    original, left = send.check_consent, []

    def after_the_change(session, *args):
        if not left:
            left.append(None)
            session.commit()  # SQLite in memory has one connection; on Postgres nothing is locked yet
            first(box, draft_id)
            left[0] = {c.name: getattr(box.get(draft_id), c.name) for c in DraftRecord.__table__.columns}
        return original(session, *args)

    monkeypatch.setattr(send, "check_consent", after_the_change)
    box.dispatcher().tick()
    now = {c.name: getattr(box.get(draft_id), c.name) for c in DraftRecord.__table__.columns}
    assert left == [now]  # the dispatcher wrote nothing to the draft
    assert box.mailbox.sent == []
    assert box.rows("send.deferred") == box.rows("send.blocked") == box.rows("send.claim") == []
    assert box.is_queued(draft_id) == (first is not cancelled)


@pytest.mark.parametrize("reason", [send_queue.EXPIRED, send_queue.NOT_A_MEMBER])
def test_voiding_an_old_request_leaves_a_newer_one(box, reason):
    draft_id = box.queued()
    with box.session() as s:
        draft = reload(s, draft_id)
        old = send_queue.live_request(draft)
        s.commit()
        asked_again(box, draft_id)
        assert send_queue.void(s, draft, old, reason) is False
    assert box.is_queued(draft_id) and box.get(draft_id).send_request_id != old.id
    assert box.rows("send.expired") == box.rows("send.request_void") == []


# --- change 3: one bad draft does not stop the others ---------------------------------------


def claimed_before(box) -> uuid.UUID:
    """A queued draft whose dispatch starts with a lookup: a send of it failed before."""
    draft_id = box.draft()
    box.now, box.mailbox.fail_next = NOW, "rejected"
    assert box.press(draft_id).outcome == "send_failed"
    box.now = NIGHT
    assert box.press(draft_id).outcome == "queued"
    return draft_id


def test_a_draft_that_keeps_failing_before_the_claim_does_not_hold_the_others(box):
    bad = claimed_before(box)
    good = [box.queued(sender=f"c{n}@example.com") for n in range(2)]
    box.set(of(bad).values(send_not_before=MORNING - timedelta(hours=1)))  # the first in line
    message_id = f"<draft-{bad}@ai-inbox.invalid>"
    box.mailbox.unreadable = {message_id}
    box.now = MORNING
    dispatcher = box.dispatcher()
    assert [dispatcher.tick() for _ in range(3)] == [0.0] * 3
    assert [box.get(d).status for d in good] == ["sent", "sent"]
    assert box.is_queued(bad) and box.get(bad).status == "send_failed"

    asked = len(box.mailbox.lookups)
    assert 0 < dispatcher.tick() <= LOOK_EVERY_S  # it backs off, alone
    assert len(box.mailbox.lookups) == asked
    late = box.draft(sender="late@example.com")
    box.now = NIGHT
    box.press(late)
    box.now = MORNING
    dispatcher.tick()
    assert box.get(late).status == "sent"  # a later arrival does not wait for it either
    box.mailbox.unreadable = set()
    box.clock += 1000
    dispatcher.tick()
    assert box.get(bad).status == "sent"


def test_a_mailbox_that_does_not_answer_pauses_the_whole_queue_and_claims_nothing(box):
    drafts = [box.queued(sender=f"c{n}@example.com") for n in range(2)]
    box.now, box.mailbox.down = MORNING, True
    dispatcher = box.dispatcher()
    first = dispatcher.tick()
    assert first > 0 and box.mailbox.lookups == [PROBE_ID]
    dispatcher.tick()
    assert box.mailbox.lookups == [PROBE_ID]  # paused: not asked again yet
    box.clock += first
    assert dispatcher.tick() > first and len(box.mailbox.lookups) == 2
    assert all(box.is_queued(d) and box.get(d).send_attempts == 0 for d in drafts)
    box.mailbox.down = False
    box.clock += 1000
    dispatcher.tick(), dispatcher.tick()
    assert [box.get(d).status for d in drafts] == ["sent", "sent"]
    assert [line for line in box.lines if "paused" in line or "again" in line] == [
        "queued sends paused error=ConnectionError; retrying",
        "queued sends working again",
    ]


def test_a_body_that_is_not_the_approved_one_ends_the_request(box):
    draft_id = box.queued()
    box.set(of(draft_id).values(body="Tampered."))
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    [row] = box.rows("send.request_void")
    assert row.payload["reason"] == "hash_mismatch"


# --- change 4: a leftover request -----------------------------------------------------------

LEFTOVERS = {
    "sent": {"status": "sent", "version": DraftRecord.version + 2},
    "sending": {"status": "sending", "version": DraftRecord.version + 1},
    "changed": {"version": DraftRecord.version + 1},
    "approved_again": {"approved_body_hash": "0" * 64},
}


@pytest.mark.parametrize("name", LEFTOVERS)
def test_a_request_left_on_a_draft_that_moved_on_is_cleared_and_never_sent(box, name):
    draft_id = box.queued()
    box.set(of(draft_id).values(**LEFTOVERS[name]))
    before = box.get(draft_id)
    box.now = MORNING
    assert box.dispatcher().tick() == LOOK_EVERY_S
    after = box.get(draft_id)
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    assert (after.status, after.version) == (before.status, before.version)
    [row] = box.rows("send.request_void")
    assert row.payload["reason"] == "draft_changed"


@pytest.mark.parametrize("name", [*LEFTOVERS, "expired"])
def test_the_selection_itself_checks_the_request(box, name):
    """Without the clean-up that runs before it."""
    draft_id = box.queued()
    box.set(of(draft_id).values(**LEFTOVERS.get(name, {"send_expires_at": MORNING})))
    with box.session() as s:
        assert send_queue.due_requests(s, ORG, MORNING) == []


@pytest.mark.parametrize(
    "change",
    [{"send_expires_at": MORNING}, {"send_request_version": 99}, {"send_request_hash": "0" * 64}],
    ids=["expired", "version", "hash"],
)
def test_the_claim_itself_checks_the_request(box, monkeypatch, change):
    """Changed after the dispatcher chose it: the claim's own WHERE refuses it."""
    draft_id = box.queued()
    box.now = MORNING
    original = send.check_consent

    def changed(session, *args):
        session.commit()
        box.set(of(draft_id).values(**change))
        return original(session, *args)

    monkeypatch.setattr(send, "check_consent", changed)
    box.dispatcher().tick()
    assert box.mailbox.sent == [] and box.get(draft_id).status == "approved"
    assert box.rows("send.claim") == []


# --- change 5: Send pressed again -----------------------------------------------------------


def test_pressing_send_again_replaces_the_request(box):
    draft_id = box.queued()
    old = box.get(draft_id).send_request_id
    assert box.press(draft_id, reviewer=OTHER_REVIEWER).outcome == "queued"
    draft = box.get(draft_id)
    assert draft.send_request_id != old and draft.send_requested_by == OTHER_REVIEWER
    assert box.rows("send.queued")[-1].payload["replaced_request_id"] == str(old)


def test_pressing_send_again_in_the_day_sends_once_and_ends_the_request(box):
    draft_id = box.queued()
    box.now = MORNING
    assert box.press(draft_id).outcome == "sent" and not box.is_queued(draft_id)
    box.dispatcher().tick()
    assert len(box.mailbox.sent) == 1


def test_pressing_send_again_and_being_blocked_ends_the_old_request(box):
    draft_id = box.queued()
    box.set(update(Contact).values(opted_out=True))
    assert box.press(draft_id).outcome == "blocked" and not box.is_queued(draft_id)
    assert box.rows("send.blocked")[0].payload["request_cleared"] is True
    box.set(update(Contact).values(opted_out=False))
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == []


@pytest.mark.parametrize("trouble", ["mailbox", "lookup"])
def test_pressing_send_again_with_no_decision_keeps_the_old_request(box, monkeypatch, trouble):
    draft_id = claimed_before(box)
    old = box.get(draft_id).send_request_id
    if trouble == "mailbox":
        monkeypatch.setattr(box.mailbox, "mailbox", "nobody knows", raising=False)
        with pytest.raises(send.SendRefused):
            box.press(draft_id)
    else:
        box.mailbox.down = True
        with pytest.raises(ConnectionError):
            box.press(draft_id)
    assert box.get(draft_id).send_request_id == old


# --- cancel and membership ------------------------------------------------------------------


def test_any_reviewer_can_cancel_and_the_draft_stays_approved(box):
    draft_id = box.queued()
    assert box.cancel(draft_id).status == "approved" and not box.is_queued(draft_id)
    [row] = box.rows("send.cancelled")
    assert row.actor == OTHER_REVIEWER and row.payload["requested_by"] == str(ANA)
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == []
    box.press(draft_id)
    assert len(box.mailbox.sent) == 1  # and it can be sent again


def test_cancelling_what_is_not_queued_or_was_replaced_is_a_conflict(box):
    draft_id = box.queued()
    with pytest.raises(review.Conflict):
        box.cancel(draft_id, uuid.uuid4())
    assert box.is_queued(draft_id)
    request_id = box.get(draft_id).send_request_id
    box.now = MORNING
    box.dispatcher().tick()
    with pytest.raises(review.Conflict):
        box.cancel(draft_id, request_id)
    assert box.get(draft_id).status == "sent" and box.rows("send.cancelled") == []


@pytest.mark.parametrize("who", ["removed", "moved", "not_a_user"])
def test_a_request_of_someone_who_left_the_org_is_not_sent(box, who):
    draft_id = box.draft()
    box.press(draft_id, reviewer="reviewer:ana" if who == "not_a_user" else REVIEWER)
    with box.session(box.owner) as s:
        member = s.get(Member, ANA)
        if who == "removed":
            s.delete(member)
        elif who == "moved":
            member.org_id = OTHER_ORG
        s.commit()
    box.now = MORNING
    box.dispatcher().tick()
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    [row] = box.rows("send.request_void")
    assert row.payload["reason"] == "not_a_member"


# --- change 6: the session and the command --------------------------------------------------


def test_each_dispatch_has_its_own_session_bound_to_its_own_reviewer(box, monkeypatch):
    for n, reviewer in enumerate((REVIEWER, OTHER_REVIEWER)):
        box.press(box.draft(sender=f"c{n}@example.com"), reviewer=reviewer)
    seen, original = [], dispatch_module.membership

    def spy(session, user_id):
        seen.append((session, session.info[USER_KEY]))  # keeps the session, so ids are not reused
        return original(session, user_id)

    monkeypatch.setattr(dispatch_module, "membership", spy)
    made, session_of = [], Dispatcher._session

    def new(self):
        session = session_of(self)
        assert USER_KEY not in session.info  # nobody is bound to a new one
        made.append(session)
        return session

    monkeypatch.setattr(Dispatcher, "_session", new)
    box.now = MORNING
    dispatcher = box.dispatcher()
    dispatcher.tick(), dispatcher.tick()
    assert {user for _, user in seen} == {str(ANA), str(BEN)} and seen[0][0] is not seen[1][0]
    assert len(set(map(id, made))) == len(made) and len(box.mailbox.sent) == 2


def _settings(**env) -> Settings:
    return Settings.from_env({"DATABASE_URL": "sqlite+pysqlite:///:memory:", **env})


def test_send_queued_asks_for_the_send_permission_and_stops_without_it(monkeypatch):
    asked = []

    def no_permission(settings, *, require_send=True):
        asked.append(require_send)
        raise RuntimeError("The Outlook token may not send; run `python -m app.cli.outlook_auth` again")

    monkeypatch.setattr(cli, "make_provider", no_permission)
    settings = _settings()
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: settings))
    with pytest.raises(SystemExit, match="--send-queued cannot send: The Outlook token may not send"):
        cli.main(["--org", ORG, "--send-queued"])
    assert asked == [True]


def test_send_queued_does_not_repeat_a_library_error(monkeypatch):
    def broken(settings, *, require_send=True):
        raise OSError(f"refused for {SENDER}")

    monkeypatch.setattr(cli, "make_provider", broken)
    with pytest.raises(SystemExit) as stopped:
        cli._dispatcher(_settings(), None, ORG)
    assert SENDER not in str(stopped.value) and "OSError" in str(stopped.value)


def test_send_queued_is_refused_in_the_demo():
    settings = _settings(DEMO_MODE="true", DEMO_SECRET="x" * 32)
    with pytest.raises(SystemExit, match="DEMO_MODE"):
        cli._dispatcher(settings, None, ORG)


# --- change 7 and the worker's loop ---------------------------------------------------------


def test_a_stop_during_a_dispatch_finishes_it_and_starts_nothing_else(box):
    draft_id = box.queued()
    _seed(box.owner, 1)
    box.now, stop = MORNING, threading.Event()
    box.mailbox.on_send = lambda _message: stop.set()
    run = Run(box.app, org=ORG, dispatch=box.dispatcher().tick)
    run.worker.run(stop)
    assert box.get(draft_id).status == "sent" and len(box.rows("send.success")) == 1
    assert _statuses(box.owner)["mail-01"] == "new"  # triage did not start


def test_a_crash_after_the_claim_leaves_sending_for_reconcile(box):
    draft_id = box.queued()
    box.now, box.mailbox.fail_next = MORNING, "crash_after_send"
    with pytest.raises(SimulatedCrash):
        box.dispatcher().tick()
    assert box.get(draft_id).status == "sending" and not box.is_queued(draft_id)
    restarted = box.dispatcher()
    assert restarted.tick() == LOOK_EVERY_S and len(box.mailbox.sent) == 1
    with box.session() as s:
        result = send.reconcile(
            s,
            box.mailbox,
            org_id=ORG,
            draft_id=draft_id,
            actor=send.SYSTEM_RECONCILE,
            now=MORNING + timedelta(minutes=11),
        )
    assert result.outcome == "sent" and len(box.mailbox.sent) == 1


def test_a_model_outage_does_not_hold_back_queued_sends(box):
    _seed(box.owner, 1)
    dispatcher = box.dispatcher()
    run = Run(box.app, org=ORG, dispatch=dispatcher.tick)
    run.llm.down = ConnectionError("model down")
    run.steps(3)
    draft_id = box.queued()
    box.now = MORNING
    assert run.step() <= LOOK_EVERY_S  # an outage pause is longer: it does not decide the wait
    assert box.get(draft_id).status == "sent"


def test_a_mail_error_does_not_stop_triage(box):
    draft_id = box.queued()
    _seed(box.owner, 1, 2)
    box.now, box.mailbox.down = MORNING, True
    run = Run(box.app, org=ORG, dispatch=box.dispatcher().tick)
    run.steps(3)
    statuses = _statuses(box.owner)
    assert (statuses["mail-01"], statuses["mail-02"]) == ("drafted", "drafted")
    assert box.is_queued(draft_id)


def test_without_the_flag_the_worker_sends_nothing(box):
    draft_id = box.queued()
    box.now = MORNING
    Run(box.app, org=ORG).steps(3)
    assert box.is_queued(draft_id) and box.mailbox.sent == []


def test_queued_replies_to_one_person_leave_oldest_first_and_within_the_limit(box):
    drafts = [box.queued() for _ in range(3)]
    for n, draft_id in enumerate(drafts):
        asked = NIGHT + timedelta(minutes=n)
        box.set(of(draft_id).values(send_requested_at=asked, send_expires_at=MORNING + timedelta(days=30)))
    box.now = MORNING
    dispatcher = box.dispatcher()
    for _ in range(3):
        dispatcher.tick()
    assert [box.get(d).status for d in drafts] == ["sent", "sent", "approved"]
    assert box.is_queued(drafts[2])
    with box.session(box.owner) as s:
        due = review.utc(s.scalar(select(DraftRecord.send_not_before).where(DraftRecord.id == drafts[2])))
    assert due == MORNING + timedelta(days=7)
    add = box.session(box.owner)
    with add:
        add_contact(add)  # still consented: a week later it goes
    box.now = due
    dispatcher.tick()
    assert box.get(drafts[2]).status == "sent"
