"""Send layer: approval, idempotency, crashes, consent, reconcile and resolve (ADR 0007)."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update

from app.db.base import Base
from app.db.models import Contact, DraftRecord
from app.domain.consent import SendPolicy
from app.domain.sending import outbound_message_id
from app.mail.fake import FakeMailProvider, SimulatedCrash
from app.send import service as send
from app.services import review
from tests.conftest import _sqlite_engine, new_session
from tests.factories import (
    NOW,
    ORG,
    OTHER_ORG,
    OTHER_REVIEWER,
    REVIEWER,
    SENDER,
    add_contact,
    add_draft,
    audit_rows,
    reload,
)

LEASE = timedelta(minutes=10)


@pytest.fixture
def clock():
    class Clock:
        now = NOW

        def __call__(self):
            return self.now

    return Clock()


@pytest.fixture
def provider(clock):
    return FakeMailProvider(messages=[], clock=clock)


def approved(session, **kw):
    draft = add_draft(session, **kw)
    review.approve(
        session,
        org_id=draft.org_id,
        draft_id=draft.id,
        reviewer=REVIEWER,
        expected_version=1,
        acknowledged_flags=draft.guardrail_flags,
        now=NOW,
    )
    return reload(session, draft.id)


def do_send(session, provider, draft, *, now=NOW, version=None, reviewer=REVIEWER, org=None, policy=None):
    return send.send_draft(
        session,
        provider,
        org_id=org or draft.org_id,
        draft_id=draft.id,
        reviewer=reviewer,
        expected_version=version if version is not None else reload(session, draft.id).version,
        now=now,
        policy=policy,
    )


def do_reconcile(session, provider, draft, now):
    return send.reconcile(
        session,
        provider,
        org_id=draft.org_id,
        draft_id=draft.id,
        actor=send.SYSTEM_RECONCILE,
        now=now,
        lease=LEASE,
    )


def do_resolve(session, provider, draft, outcome, now):
    return send.resolve_send(
        session,
        provider,
        org_id=draft.org_id,
        draft_id=draft.id,
        reviewer=REVIEWER,
        expected_version=reload(session, draft.id).version,
        outcome=outcome,
        now=now,
        lease=LEASE,
    )


# --- (A) approval ---------------------------------------------------------------------------


def test_approved_draft_is_sent_once_as_a_threaded_reply_to_the_original_sender(session, provider):
    draft = approved(session)
    result = do_send(session, provider, draft)
    assert result.outcome == "sent"
    [out] = provider.sent
    assert out.to == SENDER and out.body == draft.body and out.subject == "Re: Question about my order"
    assert out.thread_id.startswith("thread-") and out.in_reply_to.startswith("<in-")
    assert out.message_id == outbound_message_id(draft.id)
    d = reload(session, draft.id)
    assert d.status == "sent" and d.provider_message_id == "fake-sent-1" and d.sent_at is not None
    assert [r.action for r in audit_rows(session) if r.action.startswith("send.")] == [
        "send.claim",
        "send.success",
    ]
    claim = audit_rows(session, "send.claim")[0]
    assert claim.actor == REVIEWER and claim.payload["attempt"] == 1
    assert SENDER not in str([r.payload for r in audit_rows(session)])


def test_edited_draft_sends_the_edited_text(session, provider):
    draft = add_draft(session)
    review.edit_and_approve(
        session,
        org_id=ORG,
        draft_id=draft.id,
        reviewer=REVIEWER,
        expected_version=1,
        body="Edited reply text.",
        acknowledged_flags=[],
        now=NOW,
    )
    do_send(session, provider, draft)
    assert provider.sent[0].body == "Edited reply text."
    assert reload(session, draft.id).original_body != "Edited reply text."


@pytest.mark.parametrize("status", ["pending", "rejected"])
def test_unapproved_or_rejected_draft_is_never_sent(session, provider, status):
    draft = add_draft(session, status=status)
    with pytest.raises(send.Conflict):
        do_send(session, provider, draft)
    assert provider.sent == []


def test_approval_alone_never_sends(session, provider):
    approved(session)
    assert provider.sent == []


def test_body_changed_after_approval_is_refused(session, provider):
    draft = approved(session)
    session.execute(update(DraftRecord).where(DraftRecord.id == draft.id).values(body="tampered text"))
    session.commit()
    with pytest.raises(send.SendRefused):
        do_send(session, provider, draft)
    assert provider.sent == [] and reload(session, draft.id).status == "approved"
    [row] = audit_rows(session, "send.refused")
    assert row.payload["reason"] == "hash_mismatch"


def test_cross_org_send_is_not_found(session, provider):
    draft = approved(session)
    with pytest.raises(review.NotFound):
        do_send(session, provider, draft, org=OTHER_ORG)
    assert provider.sent == []


# --- (B) at most once ----------------------------------------------------------------------


def test_second_send_is_a_conflict_and_sends_nothing(session, provider):
    draft = approved(session)
    do_send(session, provider, draft)
    with pytest.raises(send.Conflict):
        do_send(session, provider, draft)
    with pytest.raises(send.Conflict):
        do_send(session, provider, draft, version=2)
    assert len(provider.sent) == 1


def test_crash_after_provider_send_is_reconciled_without_a_second_send(session, provider, clock):
    draft = approved(session)
    provider.fail_next = "crash_after_send"
    with pytest.raises(SimulatedCrash):
        do_send(session, provider, draft)
    session.rollback()
    assert reload(session, draft.id).status == "sending"
    with pytest.raises(send.Conflict):  # a stuck draft is never claimed again
        do_send(session, provider, draft)
    with pytest.raises(send.Conflict):  # nor reconciled before the lease
        do_reconcile(session, provider, draft, NOW + timedelta(minutes=1))
    result = do_reconcile(session, provider, draft, NOW + LEASE)
    assert result.outcome == "sent"
    d = reload(session, draft.id)
    assert d.status == "sent" and d.provider_message_id == "fake-sent-1"
    assert len(provider.sent) == 1
    assert audit_rows(session, "send.reconciled")[0].payload["found_by"] == "reconcile"


def test_crash_before_provider_accepts_goes_to_a_human_then_retries_with_the_same_message_id(
    session, provider, clock
):
    draft = approved(session)
    provider.fail_next = "timeout_not_sent"
    assert do_send(session, provider, draft).outcome == "send_unknown"
    assert provider.sent == []
    with pytest.raises(send.Conflict):  # send_unknown is never claimed again directly
        do_send(session, provider, draft)
    with pytest.raises(send.Conflict, match="too early"):
        do_resolve(session, provider, draft, "not_sent", NOW + timedelta(minutes=1))
    later = NOW + LEASE
    assert do_resolve(session, provider, draft, "not_sent", later).outcome == "send_failed"
    assert do_send(session, provider, draft, now=later).outcome == "sent"
    d = reload(session, draft.id)
    assert d.send_attempts == 2 and provider.sent[0].message_id == outbound_message_id(draft.id)


def test_ambiguous_error_after_the_message_left_is_found_by_reconcile(session, provider):
    draft = approved(session)
    provider.fail_next = "timeout_after_send"
    assert do_send(session, provider, draft).outcome == "send_unknown"
    assert do_reconcile(session, provider, draft, NOW).outcome == "sent"
    assert len(provider.sent) == 1


def test_resolve_not_sent_is_refused_when_the_message_is_found(session, provider, clock):
    draft = approved(session)
    provider.search_lag = timedelta(minutes=5)
    provider.fail_next = "timeout_after_send"
    do_send(session, provider, draft)
    assert do_reconcile(session, provider, draft, NOW + timedelta(minutes=1)).outcome == "send_unknown"
    clock.now = NOW + LEASE
    result = do_resolve(session, provider, draft, "not_sent", NOW + LEASE)
    assert result.outcome == "sent" and reload(session, draft.id).status == "sent"
    assert len(provider.sent) == 1


def test_retry_from_send_failed_checks_find_sent_first(session, provider, clock):
    """A provider said 'refused' but the message had left: the retry finds it and does not resend."""
    draft = approved(session)
    provider.fail_next = "rejected"
    assert do_send(session, provider, draft).outcome == "send_failed"
    # Simulate the message having left anyway under the same Message-ID.
    provider.fail_next = None
    from app.domain.mail import OutboundMessage

    provider.send(OutboundMessage(to=SENDER, subject="s", body="b", message_id=outbound_message_id(draft.id)))
    result = do_send(session, provider, draft)
    assert result.outcome == "already_sent" and reload(session, draft.id).status == "sent"
    assert len(provider.sent) == 1


def test_definite_failure_then_retry_succeeds(session, provider):
    draft = approved(session)
    provider.fail_next = "rejected"
    result = do_send(session, provider, draft)
    assert result.outcome == "send_failed" and provider.sent == []
    d = reload(session, draft.id)
    assert d.status == "send_failed" and "SendRejected" in d.send_error
    [failed] = audit_rows(session, "send.failed")
    assert "SendRejected" in failed.payload["error"]
    assert do_send(session, provider, draft).outcome == "sent"
    assert len(provider.sent) == 1


@pytest.fixture
def file_engine(tmp_path):
    engine = _sqlite_engine(f"sqlite+pysqlite:///{tmp_path / 'send.db'}", begin="BEGIN IMMEDIATE")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def concurrent_sends(engine, draft, provider, n=2):
    """Run n sends of one draft at once; return (outcomes, conflict count, errors).

    On Postgres both callers first read the draft and pass every check, then meet at a barrier,
    then race to the conditional UPDATE: the real overlap the claim must survive. SQLite with
    BEGIN IMMEDIATE serialises whole transactions, so there the threads only start together.
    """
    barrier = threading.Barrier(n, timeout=10)
    outcomes, conflicts, errors = [], [], []
    overlap = engine.dialect.name == "postgresql"
    original = send.load_message

    def check_then_wait(*args, **kwargs):
        result = original(*args, **kwargs)
        barrier.wait()  # every caller has read the draft, before the contact lock and the claim
        return result

    def run(i):
        try:
            with new_session(engine) as s:
                version = reload(s, draft.id).version
                s.rollback()
                if not overlap:
                    barrier.wait()
                try:
                    reviewer = [REVIEWER, OTHER_REVIEWER][i % 2]
                    outcomes.append(do_send(s, provider, draft, version=version, reviewer=reviewer).outcome)
                except send.Conflict:
                    conflicts.append(i)
        except BaseException as exc:  # surfaced by the caller
            errors.append(exc)

    if overlap:
        send.load_message = check_then_wait
    try:
        threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
    finally:
        send.load_message = original
    return outcomes, conflicts, errors


def test_success_that_outlives_the_lease_is_stored_even_after_reconcile(file_engine):
    """The provider call hangs past the lease; reconcile marks the draft send_unknown (search
    misses, e.g. a rewritten Message-ID); then the provider returns success: the draft is sent."""
    provider = FakeMailProvider(messages=[], clock=lambda: NOW, search_lag=timedelta(days=365))
    with new_session(file_engine) as s:
        draft = approved(s)
    reconciled = []

    def reconcile_while_in_flight(_message):
        with new_session(file_engine) as other:
            reconciled.append(do_reconcile(other, provider, draft, NOW + LEASE).outcome)

    provider.on_send = reconcile_while_in_flight
    with new_session(file_engine) as s:
        result = do_send(s, provider, draft)
    assert reconciled == ["send_unknown"]
    with new_session(file_engine) as s:
        d = reload(s, draft.id)
        assert d.status == "sent" and d.provider_message_id == "fake-sent-1"
        [row] = audit_rows(s, "send.success")
        assert row.payload["late"] is True and row.payload["outcome_stored"] is True
        assert row.payload["from_status"] == "send_unknown" and row.payload["to_status"] == "sent"
        assert row.payload["version"] == d.version
    assert result.draft.status == "sent" and len(provider.sent) == 1


def test_all_digit_provider_id_never_breaks_the_audit_write(session, provider):
    draft = approved(session)
    provider.send = lambda message: "1893456789012345"  # looks like an ID number to the PII guard
    provider.find_sent = lambda message_id: "1893456789012345"
    assert do_send(session, provider, draft).outcome == "sent"
    d = reload(session, draft.id)
    assert d.status == "sent" and d.provider_message_id == "1893456789012345"
    assert audit_rows(session, "send.success")


def test_send_error_is_masked_on_the_draft(session, provider):
    draft = approved(session)

    def boom(message):
        raise RuntimeError("Invalid To header: bob.smith@example.com, call 415-555-0134")

    provider.send = boom
    assert do_send(session, provider, draft).outcome == "send_unknown"
    error = reload(session, draft.id).send_error
    assert "bob.smith@example.com" not in error and "415-555-0134" not in error
    assert error.startswith("RuntimeError: Invalid To header: b***@example.com")


@pytest.mark.parametrize("round_", range(3))
def test_concurrent_sends_send_exactly_once(file_engine, round_):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(file_engine) as s:
        draft = approved(s)
    outcomes, conflicts, errors = concurrent_sends(file_engine, draft, provider)
    assert errors == []
    assert outcomes == ["sent"] and len(conflicts) == 1
    assert len(provider.sent) == 1
    with new_session(file_engine) as s:
        assert len(audit_rows(s, "send.claim")) == 1


# --- (C) consent ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ({"contact": False}, "no_contact"),
        ({"consents": ()}, "no_consent_email"),
        ({"consents": ("sms",)}, "no_consent_email"),
        ({"opted_out": True}, "opted_out"),
    ],
)
def test_missing_or_revoked_consent_blocks(session, provider, setup, reason):
    draft = approved(session, contact="contact" not in setup)
    if "contact" not in setup:
        add_contact(
            session, consents=setup.get("consents", ("email",)), opted_out=setup.get("opted_out", False)
        )
    result = do_send(session, provider, draft)
    assert result.outcome == "blocked" and result.reason.replace(":", "_") == reason
    assert provider.sent == [] and reload(session, draft.id).status == "approved"
    [row] = audit_rows(session, "send.blocked")
    assert row.payload["reason"] == reason and row.actor == REVIEWER


def test_consent_revoked_after_approval_blocks_at_send_time(session, provider):
    draft = approved(session)
    session.execute(update(Contact).values(consents=[]))
    session.commit()
    assert do_send(session, provider, draft).outcome == "blocked"
    assert provider.sent == []


def test_quiet_hours_defer_and_never_fail(session, provider):
    draft = approved(session)
    night = NOW.replace(hour=22)
    result = do_send(session, provider, draft, now=night)
    assert result.outcome == "deferred" and result.retry_at == (night + timedelta(days=1)).replace(hour=8)
    d = reload(session, draft.id)
    assert d.status == "approved" and d.send_not_before is not None and provider.sent == []
    assert audit_rows(session, "send.deferred")[0].payload["reason"] == "quiet_hours"
    # Later, outside quiet hours, the reviewer sends again with the same version.
    assert do_send(session, provider, draft, now=result.retry_at).outcome == "sent"


def test_quiet_hours_use_the_contact_timezone(session, provider):
    draft = approved(session)
    add_contact(session, timezone="Asia/Tokyo")  # 10:00 UTC is 19:00 in Tokyo: fine; 13:00 UTC is 22:00
    assert do_send(session, provider, draft, now=NOW.replace(hour=13)).outcome == "deferred"


def test_frequency_limit_defers(session, provider):
    policy = SendPolicy(max_sends=1)
    first, second = approved(session), approved(session)
    assert do_send(session, provider, first, policy=policy).outcome == "sent"
    result = do_send(session, provider, second, policy=policy, now=NOW + timedelta(hours=1))
    assert result.outcome == "deferred" and result.reason == "frequency_limit"
    assert reload(session, second.id).status == "approved" and len(provider.sent) == 1


def test_consents_are_per_org(session, provider):
    draft = approved(session, org_id=OTHER_ORG, contact=False)
    add_contact(session, org_id=ORG)  # same address, other org: no consent for OTHER_ORG
    assert do_send(session, provider, draft).outcome == "blocked"


# --- the second consent check, after the claim (task 2.9, ADR 0035) -------------------------


def between_claim_and_call(monkeypatch, engine, change):
    """Run `change` in a session of its own after the claim commits and before the second check."""
    original, done = send._still_permitted, []

    def changed_first(session, *args):
        session.commit()  # as the real function does first; SQLite has one writer at a time
        with new_session(engine) as other:
            assert other.scalar(select(DraftRecord.status)) == "sending"  # the claim is committed
            other.execute(change)
            other.commit()
        done.append(1)
        return original(session, *args)

    monkeypatch.setattr(send, "_still_permitted", changed_first)
    return done


REVOCATIONS = {
    "no_consent:email": update(Contact).values(consents=[]),
    "opted_out": update(Contact).values(opted_out=True),
    "no_contact": delete(Contact),
}


@pytest.mark.parametrize("reason", REVOCATIONS)
def test_consent_revoked_by_another_session_after_the_claim_stops_the_send(file_engine, monkeypatch, reason):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(file_engine) as s:
        draft = approved(s)
        done = between_claim_and_call(monkeypatch, file_engine, REVOCATIONS[reason])
        result = do_send(s, provider, draft)
        assert done and provider.sent == []
        assert (result.outcome, result.reason) == ("blocked", reason)
        d = reload(s, draft.id)
        assert (d.status, d.send_error) == ("send_failed", f"consent_revoked: {reason}")
        [row] = audit_rows(s, "send.blocked")
        assert row.payload["stage"] == "after_claim" and row.payload["to_status"] == "send_failed"
        assert row.payload["reason"] == reason.replace(":", "_")
        assert audit_rows(s, "send.failed") == []


def test_after_a_late_revocation_a_reviewer_may_send_again_with_every_check(file_engine, monkeypatch):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(file_engine) as s:
        draft = approved(s)
        with monkeypatch.context() as m:
            between_claim_and_call(m, file_engine, REVOCATIONS["opted_out"])
            do_send(s, provider, draft)
        assert do_send(s, provider, draft).outcome == "blocked"  # still opted out: no new claim
        assert reload(s, draft.id).send_attempts == 1
        add_contact(s)
        assert do_send(s, provider, draft, policy=SendPolicy(max_sends=1)).outcome == "sent"
        assert len(provider.sent) == 1


def test_the_second_check_ignores_quiet_hours_and_frequency(file_engine, monkeypatch):
    """The draft's own claim would count against a limit of one."""
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(file_engine) as s:
        draft = approved(s)
        between_claim_and_call(monkeypatch, file_engine, update(Contact).values(timezone="Asia/Tokyo"))
        now = NOW.replace(hour=13)  # 22:00 in Tokyo
        assert do_send(s, provider, draft, now=now, policy=SendPolicy(max_sends=1)).outcome == "sent"


def test_no_transaction_is_open_during_the_provider_call(session, provider):
    draft = approved(session)
    open_during_call = []
    provider.on_send = lambda _m: open_during_call.append(session.in_transaction())
    assert do_send(session, provider, draft).outcome == "sent"
    assert open_during_call == [False]


def test_an_unknown_timezone_blocks_the_send(session, provider):
    draft = approved(session)
    add_contact(session, timezone="Mars/Olympus")
    result = do_send(session, provider, draft)
    assert (result.outcome, result.reason) == ("blocked", "invalid_timezone")
    assert provider.sent == [] and reload(session, draft.id).status == "approved"


def test_a_deferral_does_not_write_to_a_draft_claimed_meanwhile(file_engine, monkeypatch):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(file_engine) as s:
        draft = approved(s)
        original = send.check_consent

        def claimed_first(session, *args):
            session.rollback()
            with new_session(file_engine) as other:
                other.execute(update(DraftRecord).values(status="sending", version=9))
                other.commit()
            return original(session, *args)

        monkeypatch.setattr(send, "check_consent", claimed_first)
        with pytest.raises(review.Conflict):
            do_send(s, provider, draft, now=NOW.replace(hour=22))
        assert reload(s, draft.id).send_not_before is None and audit_rows(s, "send.deferred") == []
