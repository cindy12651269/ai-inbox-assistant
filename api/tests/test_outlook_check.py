"""The live check's script (2.18b): what it refuses, that it only reads, and that it prints no
address, token or mail text."""

from __future__ import annotations

from contextlib import nullcontext

import pytest
from sqlalchemy import select

from app.cli import outlook_check
from app.cli.outlook_check import Refused, main, prepare, verify
from app.db.models import AuditLog, Contact, DraftRecord, Message
from app.domain.consent import Channel
from app.domain.mailbox import mailbox_id
from app.services.contacts import upsert_contact
from tests.factories import NOW, reload
from tests.graph_server import ACCOUNT_ID, TOKEN, Graph
from tests.test_send_layer import approved, do_send
from tests.test_send_mailbox import received_by

ORG = "acme"
ADDRESS = "me.test@example.com"


def contacts(session):
    return session.scalars(select(Contact)).all()


def test_prepare_records_audited_consent_for_the_one_address(session):
    prepare(session, org_id=ORG, to=ADDRESS)
    (contact,) = contacts(session)
    assert (contact.email, contact.consents, contact.opted_out) == (ADDRESS, ["email"], False)
    (row,) = session.scalars(select(AuditLog).where(AuditLog.action == "contact.create")).all()
    assert row.actor == "cli:outlook_check" and ADDRESS not in str(row.payload)


def test_prepare_keeps_other_consents_and_never_undoes_an_opt_out(session):
    upsert_contact(session, org_id=ORG, email=ADDRESS, consents=[Channel.SMS], actor="test")
    prepare(session, org_id=ORG, to=ADDRESS)
    assert contacts(session)[0].consents == ["email", "sms"]

    upsert_contact(session, org_id=ORG, email=ADDRESS, consents=[], opted_out=True, actor="test")
    session.commit()
    with pytest.raises(Refused, match="opted out"):
        prepare(session, org_id=ORG, to=ADDRESS)
    assert contacts(session)[0].opted_out


@pytest.mark.parametrize(
    "env,argv,expected",
    [
        ({"APP_ENV": "production"}, ["prepare", "--to", ADDRESS], "APP_ENV=development"),
        ({"APP_ENV": None}, ["prepare", "--to", ADDRESS], "APP_ENV=development"),
        ({"MAIL_PROVIDER": "fake"}, ["verify", "--to", ADDRESS], "MAIL_PROVIDER=outlook"),
        ({"MAIL_PROVIDER": None}, ["verify", "--to", ADDRESS], "MAIL_PROVIDER=outlook"),
        ({}, ["prepare"], "exactly one address"),
        ({}, ["prepare", "--to", ADDRESS, "--to", "other@example.com"], "exactly one address"),
        ({}, ["prepare", "--to", f"{ADDRESS},other@example.com"], "exactly one address"),
        ({}, ["prepare", "--to", f"Me <{ADDRESS}>"], "exactly one address"),
        ({}, ["prepare", "--to", ADDRESS, "other@example.com"], "usage"),
    ],
)
def test_refusals_touch_nothing_and_print_no_address(monkeypatch, env, argv, expected):
    for name, value in ({"APP_ENV": "development", "MAIL_PROVIDER": "outlook"} | env).items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(outlook_check, "make_engine", lambda url: pytest.fail("opened the database"))
    with pytest.raises(SystemExit) as stop:
        main(argv)
    assert expected in str(stop.value) and "@" not in str(stop.value)


def test_an_unexpected_error_shows_its_type_only(monkeypatch, capsys):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("MAIL_PROVIDER", "outlook")
    monkeypatch.setenv("OUTLOOK_CLIENT_ID", "client")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")

    def broken(url):
        raise RuntimeError(f"{url} {ADDRESS} {TOKEN}")

    monkeypatch.setattr(outlook_check, "make_engine", broken)
    with pytest.raises(SystemExit) as stop:
        main(["prepare", "--to", ADDRESS])
    assert str(stop.value) == "error: RuntimeError" and capsys.readouterr().out == ""


@pytest.fixture
def sent(session):
    """A reply that went out through the send layer and the fake Graph."""
    draft = approved(session)
    message = session.get(Message, draft.message_id)
    graph = Graph(NOW)
    graph.deliver("orig-1", NOW, sender=ADDRESS, subject="Hours", body="When?", conversation="c-1")
    message.sender, message.provider_id, message.thread_id = ADDRESS, "orig-1", "c-1"
    session.commit()
    received_by(session, draft, provider=mailbox_id("outlook", ACCOUNT_ID))
    prepare(session, org_id=draft.org_id, to=ADDRESS)
    assert do_send(session, graph.provider(), draft).outcome == "sent"
    graph.requests.clear()
    return graph, reload(session, draft.id)


def results(session, graph, draft, **kw):
    return dict(verify(session, graph.provider(), org_id=draft.org_id, to=ADDRESS, **{"moved": False} | kw))


def test_verify_passes_reads_only_and_changes_nothing(session, sent):
    graph, draft = sent
    before = (draft.status, draft.version, len(session.scalars(select(AuditLog)).all()))
    checks = results(session, graph, draft)
    assert len(checks) == 6 and all(checks.values())
    assert {r.method for r in graph.requests} == {"GET"}
    draft = reload(session, draft.id)
    assert (draft.status, draft.version, len(session.scalars(select(AuditLog)).all())) == before


def test_verify_after_the_reply_was_moved(session, sent):
    graph, draft = sent
    graph.folders["archive"] = {
        draft.provider_message_id: graph.folders["sentitems"].pop(draft.provider_message_id)
    }
    checks = results(session, graph, draft, moved=True)
    assert len(checks) == 5 and all(checks.values())
    assert not results(session, graph, draft)["the reply is in Sent Items"]


@pytest.mark.parametrize(
    "change,failed",
    [
        (
            {"ccRecipients": [{"emailAddress": {"address": "x@example.com"}}]},
            "the only recipient is your address",
        ),
        ({"conversationId": "other"}, "the reply is in the conversation of the message it answers"),
        ({"singleValueExtendedProperties": []}, "the property search finds exactly this reply"),
    ],
)
def test_verify_says_what_does_not_hold(session, sent, change, failed):
    graph, draft = sent
    graph.folders["sentitems"][draft.provider_message_id].update(change)
    assert results(session, graph, draft)[failed] is False


def test_verify_says_when_the_id_finds_nothing(session, sent):
    graph, draft = sent
    graph.folders["sentitems"].clear()
    assert results(session, graph, draft) == {"the id stored at sending still finds the reply": False}


def test_verify_needs_a_sent_reply_to_that_address(session, sent):
    graph, draft = sent
    with pytest.raises(Refused, match="no sent reply"):
        verify(session, graph.provider(), org_id=draft.org_id, to="other@example.com", moved=False)


@pytest.mark.parametrize(
    "model,values,expected",
    [
        (Message, {"provider": "gmail:0123456789abcdef"}, "another mailbox"),
        (DraftRecord, {"provider_message_id": None}, "no provider id"),
    ],
)
def test_verify_refuses_what_it_cannot_check(session, sent, model, values, expected):
    graph, draft = sent
    row = draft if model is DraftRecord else session.get(Message, draft.message_id)
    for name, value in values.items():
        setattr(row, name, value)
    session.commit()
    with pytest.raises(Refused, match=expected):
        results(session, graph, draft)


def test_the_command_prints_results_without_address_token_or_text(session, sent, monkeypatch, capsys):
    graph, draft = sent
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("MAIL_PROVIDER", "outlook")
    monkeypatch.setenv("OUTLOOK_CLIENT_ID", "client")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    # The fixture's own session: a second connection would see an empty in-memory database.
    monkeypatch.setattr(outlook_check, "make_engine", lambda url: None)
    monkeypatch.setattr(outlook_check, "make_sessionmaker", lambda engine: lambda: nullcontext(session))
    monkeypatch.setattr(outlook_check, "make_provider", lambda settings, require_send: graph.provider())
    main(["verify", "--to", ADDRESS, "--org", draft.org_id])
    out = capsys.readouterr().out
    assert out.count("PASS") == 6 and "FAIL" not in out
    for secret in (ADDRESS, TOKEN, "When?", draft.body, draft.provider_message_id):
        assert secret not in out
    graph.folders["sentitems"][draft.provider_message_id]["conversationId"] = "other"
    with pytest.raises(SystemExit) as stop:
        main(["verify", "--to", ADDRESS, "--org", draft.org_id])
    assert stop.value.code == 1 and "FAIL" in capsys.readouterr().out

    main(["prepare", "--to", ADDRESS, "--org", draft.org_id])
    assert capsys.readouterr().out == "consent recorded for one address\n"
