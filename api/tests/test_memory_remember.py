"""`remember` on a draft edit (task 1.8, ADR 0020): explicit, atomic, consent-checked, audited."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, ContactMemory, DraftRecord
from app.domain.memory import contact_key
from tests.factories import ORG, SENDER, add_draft, audit_rows
from tests.signin import ANA
from tests.test_api import H, client, provider, settings_box  # noqa: F401

EDIT = {"expected_version": 1, "body": "Thanks for your message, our team has noted it."}


def memories(session) -> list[ContactMemory]:
    session.rollback()  # the client shares this SQLite connection
    return list(session.scalars(select(ContactMemory)))


def test_an_edit_without_remember_remembers_nothing(client, session):  # noqa: F811
    draft = add_draft(session)
    assert client.post(f"/drafts/{draft.id}/edit", headers=H, json=EDIT).status_code == 200
    assert memories(session) == []
    assert audit_rows(session, "memory.create") == []


def test_remember_is_stored_with_the_draft_as_its_source_in_the_same_transaction(client, session):  # noqa: F811
    draft = add_draft(session)
    note = "Prefers a call after 5pm, not email"
    r = client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": note})
    assert r.status_code == 200
    [m] = memories(session)
    assert (m.source, m.source_ref, m.org_id, m.text) == ("review_edit", draft.id, ORG, note)
    assert m.contact_key == contact_key(ORG, SENDER) and m.created_by == f"reviewer:{ANA}"
    [created] = audit_rows(session, "memory.create")
    assert created.payload["source"] == "review_edit" and note not in str(created.payload)
    assert len(audit_rows(session, "draft.edit")) == 1
    session.expire_all()
    assert session.get(DraftRecord, draft.id).status == "edited"


def test_a_note_without_consent_refuses_the_whole_edit(client, session):  # noqa: F811
    draft = add_draft(session, contact=False)
    r = client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": "Likes calls"})
    assert r.status_code == 422 and "Likes calls" not in r.text and SENDER not in r.text
    session.rollback()
    row = session.get(DraftRecord, draft.id)
    assert (row.status, row.version) == ("pending", 1)
    assert memories(session) == [] and audit_rows(session) == []


@pytest.mark.parametrize("note", ["", "x" * 501])
def test_an_invalid_note_is_422_and_changes_nothing(client, session, note):  # noqa: F811
    draft = add_draft(session)
    assert (
        client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": note}).status_code == 422
    )
    session.rollback()
    assert session.get(DraftRecord, draft.id).status == "pending"
    assert memories(session) == [] and audit_rows(session) == []


def test_a_note_that_is_only_blanks_is_refused_before_the_edit(client, session):  # noqa: F811
    draft = add_draft(session)
    r = client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": "   "})
    assert r.status_code == 422
    session.rollback()
    assert session.get(DraftRecord, draft.id).status == "pending" and memories(session) == []


def test_a_stale_version_remembers_nothing(client, session):  # noqa: F811
    draft = add_draft(session)
    r = client.post(
        f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "expected_version": 7, "remember": "Likes calls"}
    )
    assert r.status_code == 409
    assert memories(session) == []


def test_repeating_the_same_edit_does_not_remember_twice(client, session):  # noqa: F811
    draft = add_draft(session)
    body = {**EDIT, "remember": "Likes calls"}
    assert client.post(f"/drafts/{draft.id}/edit", headers=H, json=body).status_code == 200
    assert client.post(f"/drafts/{draft.id}/edit", headers=H, json=body).status_code == 200
    assert len(memories(session)) == 1


def test_another_orgs_draft_gets_404_and_remembers_nothing(client, session):  # noqa: F811
    from tests.test_api import H_OTHER

    draft = add_draft(session)
    r = client.post(f"/drafts/{draft.id}/edit", headers=H_OTHER, json={**EDIT, "remember": "Likes calls"})
    assert r.status_code == 404 and memories(session) == []


def test_remember_never_sends_and_never_reaches_logs_or_audit_text(client, session, provider, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    draft = add_draft(session)
    note = "Ask maria.lopez@example.com about Orchid"
    client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": note})
    session.rollback()
    assert provider.sent == []  # approving and remembering are not sending
    dump = str([(a.payload, a.entity, a.actor) for a in session.scalars(select(AuditLog))]) + caplog.text
    for secret in (SENDER, "Orchid", "maria.lopez@"):
        assert secret not in dump


def test_the_remembered_note_is_recalled_for_the_next_message_of_that_contact(client, session):  # noqa: F811
    from app.retrieval.memory import PgContactMemory
    from tests.conftest import new_session

    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/edit", headers=H, json={**EDIT, "remember": "Prefers calls"})
    session.rollback()
    items = PgContactMemory(lambda: new_session(session.get_bind())).recall(ORG, SENDER, 5)
    assert [(i.text, i.source) for i in items] == [("Prefers calls", "review_edit")]
