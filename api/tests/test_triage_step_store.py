"""The step store (task 2.6). On Postgres the app connects as inbox_app, under row level security."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.db.models import AuditLog, Message, TriageStep
from app.db.org import bind_org
from app.domain.triage import Urgency, UrgencyLevel
from app.services import triage_steps
from app.services.triage_steps import Saved, StepStore, delete_steps

ORG, OTHER = "acme", "globex"
CLAIMED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
KEY, NEWER = "1" * 64, "2" * 64
SECRET = "synthetic-output-text"
OUTPUT = Urgency(level=UrgencyLevel.HIGH, reasons=[SECRET])


def _message(owner, org: str = ORG, *, claimed_at: datetime | None = CLAIMED_AT) -> uuid.UUID:
    with owner() as s:
        bind_org(s, org)
        message = Message(
            org_id=org,
            provider="fake",
            provider_id=str(uuid.uuid4()),
            thread_id="t",
            sender="customer@example.com",
            subject="s",
            body="b",
            received_at=CLAIMED_AT,
            triage_status="processing" if claimed_at else "new",
            triage_claimed_at=claimed_at,
        )
        s.add(message)
        s.commit()
        return message.id


def _entry(org: str, message_id: uuid.UUID, **refs) -> dict:
    return {
        "actor": "agent:triage",
        "action": "llm.call",
        "entity": f"message:{message_id}",
        "refs": {"org_id": org, **refs},
    }


def _save(store, mid, *, org=ORG, at=CLAIMED_AT, key=KEY, output=OUTPUT, audit=None) -> Saved:
    audit = [_entry(org, mid)] if audit is None else audit
    return store.save(org, mid, at, "urgency", key, output, "model-1", audit)


def _rows(owner, org: str = ORG) -> tuple[list, int]:
    """(key and output of each stored step, the number of llm.call rows)."""
    with owner() as s:
        bind_org(s, org)
        steps = s.execute(
            select(TriageStep.key_hash, TriageStep.output).where(TriageStep.org_id == org)
        ).all()
        calls = s.scalars(
            select(AuditLog.id).where(AuditLog.org_id == org, AuditLog.action == "llm.call")
        ).all()
        return [tuple(r) for r in steps], len(calls)


def test_a_stored_step_comes_back_for_the_same_key_only(app_db):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    assert store.load(ORG, mid, "urgency", KEY, Urgency) is None
    assert _save(store, mid) == Saved.STORED

    found = store.load(ORG, mid, "urgency", KEY, Urgency)
    assert found.output == OUTPUT and found.model == "model-1"
    assert store.load(ORG, mid, "urgency", NEWER, Urgency) is None
    assert store.load(ORG, mid, "draft", KEY, Urgency) is None
    assert _rows(owner)[1] == 1


def test_another_org_finds_nothing_and_stores_nothing(app_db):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    _save(store, mid)
    assert store.load(OTHER, mid, "urgency", KEY, Urgency) is None
    assert _save(store, mid, org=OTHER, key=NEWER) == Saved.LOST
    assert _rows(owner) == ([(KEY, OUTPUT.model_dump(mode="json"))], 1)
    assert _rows(owner, OTHER) == ([], 0)


def test_a_new_key_replaces_the_step_s_row(app_db):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    newer = Urgency(level=UrgencyLevel.LOW)
    _save(store, mid)
    assert _save(store, mid, key=NEWER, output=newer) == Saved.STORED
    assert _rows(owner) == ([(NEWER, newer.model_dump(mode="json"))], 2)


@pytest.mark.parametrize("status", ["taken_over", "new", "drafted"])
def test_a_run_that_lost_its_claim_writes_neither_step_nor_audit(app_db, status):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    later = CLAIMED_AT + timedelta(minutes=20)
    values = (
        {"triage_claimed_at": later}
        if status == "taken_over"
        else {"triage_status": status, "triage_claimed_at": None}
    )
    with owner() as s:
        bind_org(s, ORG)
        s.execute(update(Message).where(Message.id == mid).values(**values))
        s.commit()
    assert _save(store, mid) == Saved.LOST
    assert _rows(owner) == ([], 0)


def test_a_late_write_from_an_older_run_does_not_replace_the_newer_one(app_db):
    factory, owner = app_db
    later = CLAIMED_AT + timedelta(minutes=20)
    mid, store = _message(owner, claimed_at=later), StepStore(factory)
    assert _save(store, mid, at=later, key=NEWER) == Saved.STORED
    assert _save(store, mid, at=CLAIMED_AT, key=KEY) == Saved.LOST
    assert _rows(owner) == ([(NEWER, OUTPUT.model_dump(mode="json"))], 1)


def test_a_takeover_waits_until_the_checked_write_has_committed(app_db, monkeypatch):
    factory, owner = app_db
    with owner() as s:
        if s.get_bind().dialect.name != "postgresql":
            pytest.skip("row locks")
    mid, store = _message(owner), StepStore(factory)
    real, blocked = triage_steps._upsert, []

    def take_over_first(session, **values):
        """Between the claim check and the write, as another run would."""
        with owner() as other:
            other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            try:
                other.execute(update(Message).where(Message.id == mid).values(triage_claimed_at=None))
                other.commit()
            except OperationalError:
                blocked.append(True)
        real(session, **values)

    monkeypatch.setattr(triage_steps, "_upsert", take_over_first)
    assert _save(store, mid) == Saved.STORED
    assert blocked == [True]


def test_a_write_that_fails_leaves_nothing_behind(app_db, caplog):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    bad = _entry(ORG, mid, note="someone@example.com")  # an audit ref that looks like PII is refused
    with caplog.at_level(logging.WARNING):
        assert _save(store, mid, audit=[_entry(ORG, mid), bad]) == Saved.FAILED
    assert _rows(owner) == ([], 0)
    assert SECRET not in caplog.text


def test_an_invalid_row_is_a_miss_and_is_never_logged(app_db, caplog):
    factory, owner = app_db
    mid, store = _message(owner), StepStore(factory)
    _save(store, mid)
    with owner() as s:
        bind_org(s, ORG)
        s.execute(update(TriageStep).values(output={"level": SECRET, "reasons": [SECRET]}))
        s.commit()
    with caplog.at_level(logging.WARNING):
        assert store.load(ORG, mid, "urgency", KEY, Urgency) is None
    assert "ValidationError" in caplog.text and SECRET not in caplog.text


def test_a_database_error_on_read_is_a_miss(caplog):
    class Broken:
        def __call__(self):
            raise ConnectionError(SECRET)

    with caplog.at_level(logging.WARNING):
        assert StepStore(Broken()).load(ORG, uuid.uuid4(), "urgency", KEY, Urgency) is None
    assert "ConnectionError" in caplog.text and SECRET not in caplog.text


def test_a_failed_read_leaves_the_caller_s_session_usable(app_db):
    factory, owner = app_db
    mid = _message(owner)
    nowhere = sessionmaker()  # no engine: the query fails inside the store's own session
    with factory() as session:
        bind_org(session, ORG)
        assert session.get(Message, mid) is not None
        assert StepStore(nowhere).load(ORG, mid, "urgency", KEY, Urgency) is None
        assert session.scalar(select(Message.id).where(Message.id == mid)) == mid


def test_delete_drops_one_message_s_steps_with_the_caller_s_transaction(app_db):
    factory, owner = app_db
    mine, other, store = _message(owner), _message(owner), StepStore(factory)
    _save(store, mine)
    _save(store, other, key=NEWER)
    with factory() as session:
        bind_org(session, ORG)
        delete_steps(session, ORG, mine)
        session.rollback()
        assert store.load(ORG, mine, "urgency", KEY, Urgency) is not None
        delete_steps(session, ORG, mine)
        session.commit()
    assert [key for key, _ in _rows(owner)[0]] == [NEWER]
