"""Claim races on real Postgres (READ COMMITTED row locks), not only SQLite's database lock.

Skipped unless TEST_DATABASE_URL points at a disposable Postgres database (see tests/pg.py), e.g.
postgresql+psycopg://inbox:inbox@localhost:5432/inbox_test with the compose db.
"""

from __future__ import annotations

import threading

import pytest

from app.db.base import Base
from app.mail.fake import FakeMailProvider
from app.services import review
from tests.conftest import new_session
from tests.factories import NOW, OTHER_REVIEWER, REVIEWER, add_draft, audit_rows, reload
from tests.pg import drop_everything, empty_database, needs_postgres
from tests.test_documents import race_same_files
from tests.test_extraction_review import race_approve_and_reject, race_same_action
from tests.test_send_layer import REVOCATIONS, approved, between_claim_and_call, concurrent_sends, do_send
from tests.test_send_queue import MORNING, ONE_A_WEEK, Box

pytestmark = needs_postgres


@pytest.fixture(autouse=True)
def _allow_local_db(monkeypatch):
    """The suite blocks all sockets; this module talks to the local test database on purpose."""
    import socket

    monkeypatch.undo()
    yield socket


@pytest.fixture
def pg_engine():
    engine = empty_database()
    Base.metadata.create_all(engine)
    yield engine
    drop_everything(engine)
    engine.dispose()


@pytest.mark.parametrize("round_", range(10))
def test_concurrent_send_claims_once_on_postgres(pg_engine, round_):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(pg_engine) as s:
        draft = approved(s)
    outcomes, conflicts, errors = concurrent_sends(pg_engine, draft, provider)
    assert errors == []
    assert outcomes == ["sent"] and len(conflicts) == 1
    assert len(provider.sent) == 1
    with new_session(pg_engine) as s:
        assert len(audit_rows(s, "send.claim")) == 1
        assert reload(s, draft.id).status == "sent"


@pytest.mark.parametrize("round_", range(10))
def test_concurrent_approve_and_reject_on_postgres(pg_engine, round_):
    with new_session(pg_engine) as s:
        draft = add_draft(s)
    barrier = threading.Barrier(2, timeout=10)
    won, lost = [], []

    def act(fn):
        with new_session(pg_engine) as s:
            barrier.wait()
            try:
                won.append(fn(s))
            except review.Conflict:
                lost.append(1)

    calls = [
        lambda s: review.approve(
            s,
            org_id=draft.org_id,
            draft_id=draft.id,
            reviewer=REVIEWER,
            expected_version=1,
            acknowledged_flags=[],
            now=NOW,
        ),
        lambda s: review.reject(
            s,
            org_id=draft.org_id,
            draft_id=draft.id,
            reviewer=OTHER_REVIEWER,
            expected_version=1,
            reason="no",
            now=NOW,
        ),
    ]
    threads = [threading.Thread(target=act, args=(c,)) for c in calls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(won) == 1 and len(lost) == 1
    with new_session(pg_engine) as s:
        assert reload(s, draft.id).version == 2


@pytest.mark.parametrize("round_", range(10))
def test_concurrent_sends_of_two_drafts_respect_the_frequency_limit(pg_engine, round_):
    """Two different drafts to the same recipient, max one send per window: the contact row lock
    serialises them, so exactly one is sent and the other queued."""
    from app.domain.consent import SendPolicy
    from app.send import service as send

    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(pg_engine) as s:
        drafts = [(d.org_id, d.id) for d in (approved(s), approved(s))]
    barrier = threading.Barrier(2, timeout=10)
    original = send.load_message
    outcomes, errors = [], []

    def loaded_then_wait(*args, **kwargs):
        result = original(*args, **kwargs)
        barrier.wait()
        return result

    def run(draft):
        org_id, draft_id = draft
        try:
            with new_session(pg_engine) as s:
                result = send.send_draft(
                    s,
                    provider,
                    org_id=org_id,
                    draft_id=draft_id,
                    reviewer=REVIEWER,
                    expected_version=2,
                    now=NOW,
                    policy=SendPolicy(max_sends=1),
                )
                outcomes.append(result.outcome)
        except BaseException as exc:
            errors.append(exc)

    send.load_message = loaded_then_wait
    try:
        threads = [threading.Thread(target=run, args=(d,)) for d in drafts]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    finally:
        send.load_message = original
    assert errors == []
    assert sorted(outcomes) == ["queued", "sent"] and len(provider.sent) == 1


@pytest.mark.parametrize("round_", range(10))
def test_concurrent_fetches_with_the_same_file_on_postgres(pg_engine, round_):
    race_same_files(pg_engine)


@pytest.mark.parametrize("round_", range(10))
def test_extraction_approve_and_reject_race_on_postgres(pg_engine, monkeypatch, round_):
    race_approve_and_reject(pg_engine, monkeypatch)


@pytest.mark.parametrize("action", ["approve", "correct", "reject"])
def test_two_reviewers_doing_the_same_to_an_extraction_on_postgres(pg_engine, monkeypatch, action):
    race_same_action(pg_engine, monkeypatch, action)


@pytest.mark.parametrize("reason", REVOCATIONS)
def test_a_revocation_after_the_claim_is_seen_on_postgres(pg_engine, monkeypatch, reason):
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    with new_session(pg_engine) as s:
        draft = approved(s)
        between_claim_and_call(monkeypatch, pg_engine, REVOCATIONS[reason])
        result = do_send(s, provider, draft)
        assert (result.outcome, result.reason) == ("blocked", reason)
        assert provider.sent == [] and reload(s, draft.id).status == "send_failed"


# --- the send queue (task 2.9): real row locks, the app as inbox_app ------------------------


@pytest.fixture
def box(app_db):
    return Box(*app_db)


@pytest.fixture
def pg_only(app_db):
    if app_db[0].kw["bind"].dialect.name != "postgresql":
        pytest.skip("row locks need Postgres")


def together(*steps):
    """Run the steps at once, each in its own thread; a Conflict is an answer, not an error."""
    barrier, answers, errors = threading.Barrier(len(steps), timeout=10), [], []

    def run(name, step):
        try:
            barrier.wait()
            answers.append((name, step()))
        except review.Conflict:
            answers.append((name, "conflict"))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(str(n), step)) for n, step in enumerate(steps)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    return dict(answers)


@pytest.mark.parametrize("round_", range(10))
def test_cancel_against_dispatch_has_one_winner(pg_only, box, round_):
    draft_id = box.queued()
    request_id = box.get(draft_id).send_request_id
    box.now = MORNING
    dispatcher = box.dispatcher()
    answers = together(dispatcher.tick, lambda: box.cancel(draft_id, request_id))
    draft = box.get(draft_id)
    assert not box.is_queued(draft_id)
    if answers["1"] == "conflict":
        assert draft.status == "sent" and len(box.mailbox.sent) == 1
        assert box.rows("send.cancelled") == []
    else:
        assert draft.status == "approved" and box.mailbox.sent == []
        assert box.rows("send.claim") == [] and len(box.rows("send.cancelled")) == 1


@pytest.mark.parametrize("round_", range(10))
def test_two_workers_send_a_queued_draft_once(pg_only, box, round_):
    draft_id = box.queued()
    box.now = MORNING
    together(box.dispatcher().tick, box.dispatcher().tick)
    assert box.get(draft_id).status == "sent" and len(box.mailbox.sent) == 1
    assert len(box.rows("send.claim")) == 1


@pytest.mark.parametrize("round_", range(10))
def test_two_queued_replies_to_one_person_respect_the_limit(pg_only, box, round_):
    drafts = [box.queued(), box.queued()]
    box.now = MORNING
    workers = [box.dispatcher(policy=ONE_A_WEEK) for _ in drafts]
    # Each worker takes a draft of its own, so that the two meet at the contact's lock.
    chosen = iter(drafts)
    steps = []
    for worker in workers:
        draft_id = next(chosen)
        request_id = box.get(draft_id).send_request_id
        steps.append(lambda w=worker, d=draft_id, r=request_id: w._dispatch(d, r))
    together(*steps)
    assert len(box.mailbox.sent) == 1
    assert sorted(box.get(d).status for d in drafts) == ["approved", "sent"]
    assert len(box.rows("send.expired")) == 1  # a week away, so past its expiry: back to the reviewer


@pytest.mark.parametrize("round_", range(5))
def test_send_pressed_again_against_dispatch_sends_once(pg_only, box, round_):
    draft_id = box.queued()
    box.now = MORNING
    together(box.dispatcher().tick, lambda: box.press(draft_id).outcome)
    assert box.get(draft_id).status == "sent" and len(box.mailbox.sent) == 1
