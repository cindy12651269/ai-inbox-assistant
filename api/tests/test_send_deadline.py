"""The send deadline (ADR 0023): expiry is `send_unknown`, never "not sent", and never cancels the call."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import update

from app.config import Settings
from app.db.models import DraftRecord
from app.mail.fake import FakeMailProvider
from app.send import service as send
from app.send.deadline import DeadlineExceeded, call_in_flight, call_with_deadline
from app.services.review import Conflict
from tests.factories import NOW, REVIEWER
from tests.test_send_layer import (  # noqa: F401  (fixtures and helpers)
    LEASE,
    approved,
    audit_rows,
    do_reconcile,
    do_resolve,
    do_send,
    reload,
)


@pytest.fixture
def clock():
    return lambda: NOW


class SlowProvider(FakeMailProvider):
    """`send` blocks until `release` is set, then sends: a response that keeps trickling in."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.release = threading.Event()
        self.send_calls = 0
        self.finished = threading.Event()

    def send(self, message):
        self.send_calls += 1
        self.release.wait(timeout=10)
        try:
            return super().send(message)
        finally:
            self.finished.set()


@pytest.fixture
def slow(clock):
    p = SlowProvider(messages=[], clock=clock)
    yield p
    p.release.set()  # never leave a thread blocked
    p.finished.wait(timeout=5)


def send_with_deadline(session, provider, draft, deadline_s=0.05):
    return send.send_draft(
        session,
        provider,
        org_id=draft.org_id,
        draft_id=draft.id,
        reviewer=REVIEWER,
        expected_version=reload(session, draft.id).version,
        now=NOW,
        deadline_s=deadline_s,
    )


def test_a_fast_provider_is_unchanged_by_a_deadline(session, clock):
    provider = FakeMailProvider(messages=[], clock=clock)
    draft = approved(session)
    assert send_with_deadline(session, provider, draft, 5).outcome == "sent"
    assert len(provider.sent) == 1
    assert not audit_rows(session, "send.deadline_exceeded")


def test_deadline_expiry_is_send_unknown_with_the_claim_kept(session, slow):
    draft = approved(session)
    result = send_with_deadline(session, slow, draft)
    assert result.outcome == "send_unknown"
    d = reload(session, draft.id)
    assert d.status == "send_unknown" and d.send_claimed_at is not None and d.outbound_message_id
    [row] = audit_rows(session, "send.deadline_exceeded")
    assert row.payload["attempt"] == 1 and row.payload["call_may_still_run"] is True
    assert "@" not in str(row.payload)
    assert call_in_flight(d.outbound_message_id)  # the call was not cancelled


def test_no_automatic_resend_after_send_unknown(session, slow):
    draft = approved(session)
    send_with_deadline(session, slow, draft)
    with pytest.raises(Conflict):  # send_unknown can never be claimed directly
        send_with_deadline(session, slow, draft)
    do_reconcile(session, slow, draft, NOW + timedelta(seconds=1))  # reconcile never sends
    slow.release.set()
    assert slow.finished.wait(timeout=5)
    assert slow.send_calls == 1 and len(slow.records) == 1


def test_a_late_success_after_the_deadline_is_confirmed_by_reconcile(session, slow):
    draft = approved(session)
    send_with_deadline(session, slow, draft)
    assert do_reconcile(session, slow, draft, NOW + timedelta(seconds=1)).outcome == "send_unknown"
    slow.release.set()
    assert slow.finished.wait(timeout=5)
    result = do_reconcile(session, slow, draft, NOW + timedelta(seconds=2))
    assert result.outcome == "sent"
    d = reload(session, draft.id)
    assert d.status == "sent" and d.provider_message_id == "fake-sent-1"
    assert slow.send_calls == 1


def test_the_lease_is_not_released_while_the_call_may_still_run(session, slow):
    draft = approved(session)
    send_with_deadline(session, slow, draft)
    claimed_at = reload(session, draft.id).send_claimed_at
    after_lease = NOW + LEASE + timedelta(seconds=1)
    # Past the lease and the mailbox still misses, but the call is running: not_sent is refused.
    with pytest.raises(Conflict, match="may still be running"):
        do_resolve(session, slow, draft, "not_sent", after_lease)
    d = reload(session, draft.id)
    assert d.status == "send_unknown" and d.send_claimed_at == claimed_at
    # A new attempt is refused too (resolve is the only way back to a sendable state).
    with pytest.raises(Conflict):
        send_with_deadline(session, slow, draft)
    # Once the call has ended and the message is findable, the truth wins over what a human said.
    slow.release.set()
    assert slow.finished.wait(timeout=5)
    assert do_resolve(session, slow, draft, "not_sent", after_lease).outcome == "sent"


def test_a_stale_sending_claim_is_not_reconciled_while_its_call_runs(session, clock, monkeypatch):
    provider = FakeMailProvider(messages=[], clock=clock)
    draft = approved(session)
    send_with_deadline(session, provider, draft, 5)  # sent; now fake a hung claim
    session.execute(
        update(DraftRecord)
        .where(DraftRecord.id == draft.id)
        .values(status="sending", sent_at=None, provider_message_id=None)
    )
    session.commit()
    provider.records.clear()  # the mailbox does not have it (yet)
    monkeypatch.setattr(send, "call_in_flight", lambda key: True)
    with pytest.raises(Conflict, match="still running"):
        do_reconcile(session, provider, draft, NOW + LEASE + timedelta(seconds=1))
    assert reload(session, draft.id).status == "sending"
    monkeypatch.setattr(send, "call_in_flight", lambda key: False)
    assert (
        do_reconcile(session, provider, draft, NOW + LEASE + timedelta(seconds=1)).outcome == "send_unknown"
    )


def test_call_with_deadline_reraises_errors_and_crashes():
    class Boom(BaseException):
        pass

    def raise_boom():
        raise Boom

    with pytest.raises(Boom):
        call_with_deadline(raise_boom, 5, "k1")
    with pytest.raises(ValueError):
        call_with_deadline(lambda: (_ for _ in ()).throw(ValueError("x")), 5, "k2")
    assert call_with_deadline(lambda: 7, None, "k3") == 7
    event = threading.Event()
    with pytest.raises(DeadlineExceeded):
        call_with_deadline(lambda: event.wait(5), 0.02, "k4")
    event.set()


def test_send_deadline_config():
    assert Settings.from_env({}).send_deadline_s == 120.0
    assert Settings.from_env({"SEND_DEADLINE_S": "30"}).send_deadline_s == 30.0
    with pytest.raises(ValueError, match="below"):
        Settings.from_env({"SEND_DEADLINE_S": "300"})
