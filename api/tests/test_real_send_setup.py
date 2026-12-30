"""Dev-only setup for the real send check (#66): one message, own address only, no broad fetch."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cli import real_send_setup
from app.cli.real_send_setup import QUERY, SetupRefused, run
from app.db.models import AuditLog, Contact, DraftRecord, Message
from app.domain.mailbox import mailbox_id
from app.mail.gmail import GmailProvider
from tests.test_gmail_parse import ADDRESS, HEADERS, _plain, _StubMessages, _StubService
from tests.test_triage_flow import ScriptedLLM, _deps

ORG = "acme"
SELF = "maria.lopez@example.com"  # the sender in the shared test HEADERS


def _gmail(ids: list[str]):
    stub = _StubMessages([{"messages": [{"id": i} for i in ids]}], {i: _plain(i) for i in ids})
    gets: list[str] = []
    original = stub.get

    def get(*, userId, id, format):
        gets.append(id)
        return original(userId=userId, id=id, format=format)

    stub.get = get
    return GmailProvider(_StubService(stub)), stub, gets


def _sender() -> str:
    return next(h["value"] for h in HEADERS if h["name"] == "From")


def test_the_fixture_sender_is_what_the_tests_assume():
    assert SELF in _sender()


@pytest.mark.parametrize("ids", [[], ["a", "b"]])
def test_refuses_unless_exactly_one_message_matches_and_downloads_none(session, ids):
    gmail, stub, gets = _gmail(ids)
    llm = ScriptedLLM()
    with pytest.raises(SetupRefused, match="expected exactly 1"):
        run(session, gmail, _deps(llm), org_id=ORG, self_email=SELF)
    assert stub.list_calls[0]["q"] == QUERY
    assert gets == [] and llm.calls == []
    assert session.scalars(select(Message)).all() == []
    assert session.scalars(select(Contact)).all() == []


def test_refuses_a_message_not_from_the_given_address(session):
    gmail, _stub, _gets = _gmail(["a"])
    llm = ScriptedLLM()
    with pytest.raises(SetupRefused, match="not from"):
        run(session, gmail, _deps(llm), org_id=ORG, self_email="someone.else@example.org")
    assert session.scalars(select(Message)).all() == [] and llm.calls == []


def test_stores_one_message_consents_only_own_address_and_returns_draft(session):
    gmail, _stub, gets = _gmail(["a"])
    llm = ScriptedLLM()
    draft_id, version = run(session, gmail, _deps(llm), org_id=ORG, self_email=SELF.upper())
    assert gets == ["a"] and len(llm.calls) == 3
    [message] = session.scalars(select(Message)).all()
    assert (message.org_id, message.provider) == (ORG, mailbox_id("gmail", ADDRESS))
    [contact] = session.scalars(select(Contact)).all()
    assert (contact.org_id, contact.email) == (ORG, SELF)
    assert (contact.consents, contact.opted_out) == (["email"], False)
    draft = session.get(DraftRecord, draft_id)
    assert draft.status == "pending" and draft.version == version
    actions = {a.action for a in session.scalars(select(AuditLog))}
    assert {"contact.create", "mail.fetch"} <= actions


def test_audit_never_holds_the_address(session):
    gmail, _stub, _gets = _gmail(["a"])
    run(session, gmail, _deps(ScriptedLLM()), org_id=ORG, self_email=SELF)
    assert all(SELF not in repr((a.entity, a.payload)) for a in session.scalars(select(AuditLog)))


def test_main_refuses_outside_development(monkeypatch, capsys):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(SystemExit, match="APP_ENV=development"):
        real_send_setup.main(["--self-email", SELF])
    monkeypatch.delenv("APP_ENV")
    with pytest.raises(SystemExit, match="APP_ENV=development"):
        real_send_setup.main(["--self-email", SELF])
    assert capsys.readouterr().out == ""
