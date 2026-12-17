"""Contact memory (task 1.8, ADR 0020): rules, service, recall and the flow."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.models import AuditLog, ContactMemory, Message
from app.domain.memory import MAX_TEXT, MemoryRefused, MemorySource, clean_text, contact_key, may_remember
from app.flow.state import MAX_LLM_ATTEMPTS  # noqa: F401  (keeps the import graph honest)
from app.retrieval.memory import PgContactMemory
from app.services import memory as svc
from app.services.memory import VersionConflict
from app.services.triage import triage_message
from tests.conftest import new_session
from tests.factories import add_contact, audit_rows
from tests.stubs import StaticKnowledgeBase
from tests.test_triage_flow import PASSAGES, ScriptedLLM, _deps

SENDER = "maria.garcia@example.com"
ACTOR = "reviewer:rev-1"


def add_message(session, org="acme", sender=SENDER, n=1) -> Message:
    m = Message(
        org_id=org,
        provider="fake",
        provider_id=f"p-{org}-{n}",
        thread_id=f"t-{n}",
        sender=sender,
        subject="Order arrived damaged",
        body="It arrived damaged.",
        received_at=datetime(2026, 11, 6, 8, tzinfo=UTC),
    )
    session.add(m)
    session.commit()
    return m


def remember(session, msg, text="Prefers phone calls", source=MemorySource.MANUAL, **kw):
    memory = svc.create_memory(
        session, org_id=msg.org_id, message_id=msg.id, text=text, source=source, actor=ACTOR, **kw
    )
    session.commit()
    return memory


# --- domain ------------------------------------------------------------------------------------


def test_contact_key_is_stable_case_insensitive_and_per_org():
    assert contact_key("acme", "Maria@Example.com ") == contact_key("acme", "maria@example.com")
    assert contact_key("acme", SENDER) != contact_key("globex", SENDER)
    assert len(contact_key("acme", SENDER)) == 64 and SENDER not in contact_key("acme", SENDER)


def test_text_is_trimmed_bounded_and_masked():
    assert clean_text("  Likes email  ") == "Likes email"
    assert "maria@example.com" not in clean_text("Write to maria@example.com")
    for bad in ("", "   ", "x" * (MAX_TEXT + 1)):
        with pytest.raises(MemoryRefused):
            clean_text(bad)


@pytest.mark.parametrize(
    ("source", "has_contact", "consents", "opted_out", "allowed"),
    [
        (MemorySource.MANUAL, False, (), False, True),
        (MemorySource.MANUAL, True, ("email",), True, True),
        (MemorySource.REVIEW_EDIT, True, ("email",), False, True),
        (MemorySource.MESSAGE, True, ("sms",), False, True),
        (MemorySource.REVIEW_EDIT, False, (), False, False),
        (MemorySource.REVIEW_EDIT, True, (), False, False),
        (MemorySource.MESSAGE, True, ("email",), True, False),
    ],
)
def test_consent_rule(source, has_contact, consents, opted_out, allowed):
    assert may_remember(source, has_contact=has_contact, consents=consents, opted_out=opted_out) is allowed


# --- service -----------------------------------------------------------------------------------


def test_create_keeps_source_and_audits_without_text_or_address(session):
    msg = add_message(session)
    m = remember(session, msg, "Prefers calls. Mail maria@example.com not +1 415 555 0134")
    assert (m.source, m.org_id, m.version, m.created_by) == ("manual", "acme", 1, ACTOR)
    assert m.contact_key == contact_key("acme", SENDER)
    assert "maria@example.com" not in m.text and "555 0134" not in m.text
    [row] = audit_rows(session, "memory.create")
    dump = str([row.payload, row.entity, row.actor])
    assert row.payload["memory_id"] == str(m.id) and row.payload["source"] == "manual"
    assert row.payload["text_length"] == len(m.text)
    for secret in (SENDER, "Prefers", "maria@", "Mail"):
        assert secret not in dump


def test_nothing_in_the_database_but_the_key_names_the_contact(session):
    remember(session, add_message(session))
    columns = {c.name for c in ContactMemory.__table__.columns}
    assert "contact_email" not in columns and "email" not in columns


def test_non_manual_memory_needs_a_consenting_contact(session):
    msg = add_message(session)
    with pytest.raises(MemoryRefused) as info:
        svc.create_memory(
            session, org_id="acme", message_id=msg.id, text="x", source=MemorySource.REVIEW_EDIT, actor=ACTOR
        )
    assert SENDER not in str(info.value)
    add_contact(session, org_id="acme", email=SENDER, consents=("email",))
    assert remember(session, msg, source=MemorySource.REVIEW_EDIT).source == "review_edit"
    add_contact(session, org_id="acme", email=SENDER, consents=("email",), opted_out=True)
    with pytest.raises(MemoryRefused):
        remember(session, msg, source=MemorySource.MESSAGE)
    assert remember(session, msg, "Manual still fine").source == "manual"


def test_message_source_defaults_its_source_ref_to_the_message(session):
    msg = add_message(session)
    add_contact(session, org_id="acme", email=SENDER)
    assert remember(session, msg, source=MemorySource.MESSAGE).source_ref == msg.id


def test_another_orgs_message_is_not_found(session):
    other = add_message(session, org="globex")
    with pytest.raises(LookupError):
        svc.create_memory(
            session, org_id="acme", message_id=other.id, text="x", source=MemorySource.MANUAL, actor=ACTOR
        )


def test_org_isolation_of_list_update_delete_and_recall(session):
    mine, theirs = add_message(session), add_message(session, org="globex")
    a, b = remember(session, mine, "acme fact"), remember(session, theirs, "globex fact")
    assert [m.id for m in svc.list_memories(session, "acme")] == [a.id]
    assert [m.id for m in svc.list_memories(session, "acme", contact=b.contact_key)] == []
    with pytest.raises(LookupError):
        svc.update_memory(session, org_id="acme", memory_id=b.id, expected_version=1, text="x", actor=ACTOR)
    with pytest.raises(LookupError):
        svc.delete_memory(session, org_id="acme", memory_id=b.id, expected_version=1, actor=ACTOR)
    session.rollback()
    sessions = lambda: new_session(session.get_bind())  # noqa: E731
    assert [i.text for i in PgContactMemory(sessions).recall("acme", SENDER, 5)] == ["acme fact"]
    assert [i.text for i in PgContactMemory(sessions).recall("globex", SENDER, 5)] == ["globex fact"]
    assert session.get(ContactMemory, b.id).text == "globex fact"


def test_update_bumps_the_version_and_audits_lengths_only(session):
    m = remember(session, add_message(session), "old text")
    changed = svc.update_memory(
        session, org_id="acme", memory_id=m.id, expected_version=1, text="new longer text", actor=ACTOR
    )
    session.commit()
    assert (changed.text, changed.version) == ("new longer text", 2)
    [row] = audit_rows(session, "memory.update")
    assert row.payload["old_length"] == 8 and row.payload["new_length"] == 15
    assert row.payload["changed"] == ["text"]


def test_a_stale_version_is_refused_for_update_and_delete(session):
    m = remember(session, add_message(session))
    svc.update_memory(session, org_id="acme", memory_id=m.id, expected_version=1, text="v2", actor=ACTOR)
    session.commit()
    with pytest.raises(VersionConflict):
        svc.update_memory(
            session, org_id="acme", memory_id=m.id, expected_version=1, text="late", actor=ACTOR
        )
    with pytest.raises(VersionConflict):
        svc.delete_memory(session, org_id="acme", memory_id=m.id, expected_version=1, actor=ACTOR)
    session.rollback()
    assert session.get(ContactMemory, m.id).text == "v2"
    svc.delete_memory(session, org_id="acme", memory_id=m.id, expected_version=2, actor=ACTOR)
    session.commit()
    assert session.get(ContactMemory, m.id) is None


def test_delete_leaves_an_audit_row_without_the_text(session):
    m = remember(session, add_message(session), "Secret preference")
    svc.delete_memory(session, org_id="acme", memory_id=m.id, expected_version=1, actor=ACTOR)
    session.commit()
    [row] = audit_rows(session, "memory.delete")
    assert row.payload["memory_id"] == str(m.id) and "Secret" not in str(row.payload)
    assert "Secret" not in str([a.payload for a in session.scalars(select(AuditLog))])


def test_the_database_rejects_a_bad_source_and_empty_text(session):
    for source, text in (("guess", "x"), ("manual", "")):
        session.add(
            ContactMemory(
                org_id="acme",
                contact_key="k",
                text=text,
                source=source,
                created_by=ACTOR,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


# --- recall and the flow -----------------------------------------------------------------------


def test_recall_returns_the_most_recently_changed_first_and_at_most_k(session):
    msg = add_message(session)
    first, second, third = (remember(session, msg, f"fact {i}") for i in range(3))
    base = datetime(2026, 12, 1, tzinfo=UTC)
    for offset, m in enumerate((first, second, third)):
        m.updated_at = base + timedelta(days=offset)
    session.commit()
    sessions = lambda: new_session(session.get_bind())  # noqa: E731
    items = PgContactMemory(sessions).recall("acme", SENDER.upper(), 2)
    assert [i.text for i in items] == ["fact 2", "fact 1"]
    assert items[0].source == "manual" and uuid.UUID(items[0].id) == third.id


def test_memories_reach_the_draft_prompt_and_the_audit_trail_and_deleted_ones_do_not(session):
    msg = add_message(session)
    keep, drop = (
        remember(session, msg, "Prefers phone calls"),
        remember(session, msg, "Hates exclamation marks"),
    )
    sessions = lambda: new_session(session.get_bind())  # noqa: E731
    llm = ScriptedLLM()
    deps = _deps(llm, kb=StaticKnowledgeBase(PASSAGES), memory=PgContactMemory(sessions))
    assert triage_message(session, msg.id, deps).outcome == "drafted"
    prompt = llm.calls[-1].prompt
    assert "Prefers phone calls" in prompt and "Hates exclamation marks" in prompt
    [retrieve] = audit_rows(session, "triage.retrieve")
    assert set(retrieve.payload["memory_ids"]) == {str(keep.id), str(drop.id)}
    assert "Prefers" not in str(retrieve.payload)

    svc.delete_memory(session, org_id="acme", memory_id=drop.id, expected_version=1, actor=ACTOR)
    session.commit()
    again = add_message(session, n=2)
    llm2 = ScriptedLLM()
    deps2 = _deps(llm2, kb=StaticKnowledgeBase(PASSAGES), memory=PgContactMemory(sessions))
    triage_message(session, again.id, deps2)
    assert "Hates exclamation marks" not in llm2.calls[-1].prompt
    assert "Prefers phone calls" in llm2.calls[-1].prompt
