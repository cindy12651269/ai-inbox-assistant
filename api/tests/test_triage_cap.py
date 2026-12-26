"""The monthly cap in triage (task 2.3, ADR 0027). On Postgres the app connects as inbox_app."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import AuditLog, Message, Org, Subscription, Usage
from app.db.org import bind_org
from app.domain import billing as rules
from app.domain.audit_view import details
from app.services import billing, triage
from app.services.triage import triage_message, triage_new
from tests.pg import needs_postgres
from tests.test_triage_flow import ScriptedLLM, _deps

ORG = "acme"


@pytest.fixture(autouse=True)
def small_caps(monkeypatch):
    monkeypatch.setattr(rules, "FREE_CAP", 2)
    monkeypatch.setattr(rules, "PRO_CAP", 4)


def _seed(owner, messages: int, *, org_row: bool = True) -> list:
    """`new` messages of ORG, oldest first; returns their ids."""
    with owner() as s:
        bind_org(s, ORG)
        if org_row:
            s.add(Org(org_id=ORG, name="Acme"))
        rows = [
            Message(
                org_id=ORG,
                provider="fake",
                provider_id=f"p-{n}",
                thread_id=f"t-{n}",
                sender="customer@example.com",
                subject="Order arrived damaged",
                body="My table arrived damaged.",
                received_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=n),
            )
            for n in range(messages)
        ]
        s.add_all(rows)
        s.commit()
        return [m.id for m in rows]


def _all(owner, column, *where):
    with owner() as s:
        bind_org(s, ORG)
        return list(s.scalars(select(column).where(*where)))


def _run(factory, llm=None) -> list[str]:
    with factory() as s:
        bind_org(s, ORG)
        return [r.outcome for r in triage_new(s, _deps(llm or ScriptedLLM()), org_id=ORG)]


def _one(factory, message_id, llm=None) -> str:
    with factory() as s:
        bind_org(s, ORG)
        return triage_message(s, message_id, _deps(llm or ScriptedLLM())).outcome


def test_at_the_cap_nothing_is_called_and_the_message_stays_new(app_db):
    factory, owner = app_db
    _seed(owner, 4)
    llm = ScriptedLLM()
    assert _run(factory, llm) == ["drafted", "drafted", "capped", "capped"]
    assert len(llm.calls) == 6  # classify, urgency and draft, for two messages
    assert sorted(_all(owner, Message.triage_status)) == ["drafted", "drafted", "new", "new"]
    assert len(_all(owner, Usage.id)) == 2
    # One attempt is recorded, not one for every message that is waiting.
    [capped] = _all(owner, AuditLog, AuditLog.action == "triage.capped")
    assert details(capped.action, capped.payload) == {"used": 2, "cap": 2}


def test_an_upgrade_and_a_new_month_let_the_waiting_messages_run(app_db, monkeypatch):
    factory, owner = app_db
    _seed(owner, 7)
    assert _run(factory).count("drafted") == 2
    with owner() as s:
        bind_org(s, ORG)
        s.add(Subscription(org_id=ORG, status="active"))
        s.commit()
    assert _run(factory) == ["drafted", "drafted", "capped", "capped", "capped"]
    monkeypatch.setattr(triage, "_now", lambda: datetime.now(UTC) + timedelta(days=40))
    assert _run(factory) == ["drafted", "drafted", "drafted"]


def test_a_failed_run_is_counted_once_and_its_retry_runs_at_the_cap(app_db):
    factory, owner = app_db
    first, second, third = _seed(owner, 3)
    broken = ScriptedLLM(classify=RuntimeError("down"))
    with pytest.raises(RuntimeError):
        _one(factory, third, broken)
    assert _one(factory, first) == "drafted"
    assert len(_all(owner, Usage.id)) == 2  # the failed run stays counted
    # The capped message comes first; the counted retry behind it still runs.
    assert _run(factory) == ["capped", "drafted"]
    assert len(_all(owner, Usage.id)) == 2
    assert _all(owner, Message.triage_status, Message.id == second) == ["new"]


def test_an_already_triaged_message_is_skipped_not_capped(app_db):
    factory, owner = app_db
    first, _ = _seed(owner, 2)
    _run(factory)
    with owner() as s:  # triaged before there was a cap: no usage row
        bind_org(s, ORG)
        s.query(Usage).filter(Usage.message_id == first).delete()
        s.add(Subscription(org_id=ORG, status="canceled"))
        s.commit()
    assert _one(factory, first) == "skipped"
    assert first not in _all(owner, Usage.message_id)
    assert _all(owner, AuditLog, AuditLog.action == "triage.capped") == []


def test_a_lost_claim_adds_no_usage_row(app_db):
    factory, owner = app_db
    [message] = _seed(owner, 1)
    with owner() as s:  # another run holds it
        bind_org(s, ORG)
        s.execute(update(Message).values(triage_status="processing", triage_claimed_at=datetime.now(UTC)))
        s.commit()
    assert _one(factory, message) == "skipped"
    assert _all(owner, Usage.id) == []


def test_an_org_with_no_row_in_orgs_is_not_metered(app_db):
    factory, owner = app_db
    _seed(owner, 3, org_row=False)
    assert _run(factory) == ["drafted"] * 3
    assert _all(owner, Usage.id) == []


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_runs_cannot_both_take_the_last_place(app_db, monkeypatch):
    factory, owner = app_db
    monkeypatch.setattr(rules, "FREE_CAP", 1)
    messages = _seed(owner, 2)
    # Holds a run between counting and committing for as long as another one could join it.
    both = threading.Barrier(2)

    def has_room(used, cap):
        try:
            both.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return rules.has_room(used, cap)

    monkeypatch.setattr(billing, "has_room", has_room)
    outcomes: list[str] = []
    threads = [threading.Thread(target=lambda m=m: outcomes.append(_one(factory, m))) for m in messages]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["capped", "drafted"]
    assert len(_all(owner, Usage.id)) == 1
