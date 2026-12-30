"""A reply leaves, or is looked up, only through the mailbox that received the message (ADR 0032)."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.cli import reconcile_sends
from app.db.models import Message
from app.domain.mailbox import MailboxUnknown, mailbox_id
from app.mail.fake import FakeMailProvider, SimulatedCrash
from app.send import service as send
from tests.factories import NOW, ORG, audit_rows, reload
from tests.graph_server import Graph
from tests.imap_server import MailServer
from tests.test_send_layer import LEASE, approved, do_reconcile, do_resolve, do_send

GMAIL = mailbox_id("gmail", "owner@example.com")
OTHER_GMAIL = mailbox_id("gmail", "other@example.com")
IMAP = MailServer().provider().mailbox  # as the real provider names it
OUTLOOK = Graph(NOW).provider().mailbox
LATER = NOW + LEASE * 2


class Watched(FakeMailProvider):
    """A mailbox of any identity that records every call made to it."""

    def __init__(self, mailbox) -> None:
        super().__init__(messages=[], clock=lambda: NOW)
        self._identity = mailbox
        self.calls: list[str] = []

    @property
    def mailbox(self):
        if isinstance(self._identity, Exception):
            raise self._identity
        return self._identity

    def send(self, message):
        self.calls.append("send")
        return super().send(message)

    def find_sent(self, message_id):
        self.calls.append("find_sent")
        return super().find_sent(message_id)

    def list_sent_in_thread(self, thread_id, after):
        self.calls.append("list_sent_in_thread")
        return super().list_sent_in_thread(thread_id, after)


def received_by(session, draft, *, provider, source="email"):
    session.execute(
        update(Message).where(Message.id == draft.message_id).values(provider=provider, source=source)
    )
    session.commit()


def unknown_send(session, stored):
    """A draft in send_unknown, sent through the right mailbox."""
    draft = approved(session)
    received_by(session, draft, provider=stored)
    provider = Watched(stored if ":" in stored else "fake")
    provider.fail_next = "timeout_not_sent"
    assert do_send(session, provider, draft).outcome == "send_unknown"
    return reload(session, draft.id)


def operations(session, provider, draft):
    if draft.status == "approved":
        return [lambda: do_send(session, provider, draft)]
    return [
        lambda: do_reconcile(session, provider, draft, LATER),
        lambda: do_resolve(session, provider, draft, "sent", LATER),
        lambda: do_resolve(session, provider, draft, "not_sent", LATER),
    ]


def assert_refused(session, provider, draft, reason):
    before = (draft.status, draft.version, draft.send_attempts)
    for operation in operations(session, provider, draft):
        with pytest.raises(send.SendRefused):
            operation()
        assert audit_rows(session, "send.refused")[-1].payload["reason"] == reason
    after = reload(session, draft.id)
    assert (after.status, after.version, after.send_attempts) == before
    assert provider.calls == []


@pytest.mark.parametrize(
    "stored,configured",
    [
        ("fake", IMAP),
        (IMAP, "fake"),
        (IMAP, GMAIL),
        (GMAIL, IMAP),
        ("fake", GMAIL),
        (GMAIL, OTHER_GMAIL),
        (GMAIL, "fake"),
        (IMAP, OUTLOOK),
        (OUTLOOK, IMAP),
        (OUTLOOK, "fake"),
        (OUTLOOK, GMAIL),
        (GMAIL, OUTLOOK),
        ("fake", OUTLOOK),
        (OUTLOOK, mailbox_id("outlook", "someone-else")),
        (IMAP, mailbox_id("imap", "imap.example.com/someone")),
        ("gmail", "fake"),
        ("gmail", IMAP),
        ("demo", "fake"),
        ("demo", GMAIL),
        ("form", "fake"),
        ("", "fake"),
        ("smtp", "fake"),
    ],
)
def test_send_is_refused_from_any_other_mailbox(session, stored, configured):
    draft = approved(session)
    received_by(session, draft, provider=stored)
    assert_refused(session, Watched(configured), reload(session, draft.id), "wrong_mailbox")


@pytest.mark.parametrize("stored,configured", [(IMAP, OUTLOOK), (GMAIL, "fake"), ("fake", IMAP)])
def test_reconcile_and_resolve_are_refused_from_any_other_mailbox(session, stored, configured):
    draft = unknown_send(session, stored)
    assert_refused(session, Watched(configured), draft, "wrong_mailbox")


@pytest.mark.parametrize("identity", [MailboxUnknown("no"), OSError("offline"), "", "gmail", None, "imap:x"])
def test_a_provider_that_cannot_name_its_mailbox_is_an_error(session, identity):
    draft = approved(session)
    assert_refused(session, Watched(identity), draft, "mailbox_unknown")


def test_a_message_that_is_not_mail_is_never_sent(session):
    draft = approved(session)
    received_by(session, draft, provider="fake", source="form")
    assert_refused(session, Watched("fake"), reload(session, draft.id), "unverified_sender")


@pytest.mark.parametrize(
    "stored,configured",
    [("fake", "fake"), (GMAIL, GMAIL), ("gmail", GMAIL), (IMAP, IMAP), (OUTLOOK, OUTLOOK)],
)
def test_the_receiving_mailbox_sends(session, stored, configured):
    draft = approved(session)
    received_by(session, draft, provider=stored)
    provider = Watched(configured)
    assert do_send(session, provider, draft).outcome == "sent"
    assert provider.calls == ["send"]


def test_the_refusal_comes_before_consent(session):
    draft = approved(session, contact=False)  # consent alone would answer `blocked`
    received_by(session, draft, provider=IMAP)
    assert_refused(session, Watched("fake"), reload(session, draft.id), "wrong_mailbox")
    assert audit_rows(session, "send.blocked") == []


def test_a_crashed_claim_is_not_reconciled_from_another_mailbox(session):
    draft = approved(session)
    provider = Watched("fake")
    provider.fail_next = "crash_after_send"
    with pytest.raises(SimulatedCrash):
        do_send(session, provider, draft)
    session.rollback()
    other = Watched(IMAP)
    with pytest.raises(send.SendRefused):
        do_reconcile(session, other, reload(session, draft.id), LATER)
    assert reload(session, draft.id).status == "sending" and other.calls == []


def test_reconcile_sends_counts_refused_drafts_on_their_own(session, engine, monkeypatch, capsys):
    unknown_send(session, IMAP)
    session.close()  # the command opens its own on the same in-memory database
    monkeypatch.setattr(reconcile_sends, "make_provider", lambda settings: Watched(OUTLOOK))
    monkeypatch.setattr(reconcile_sends, "make_engine", lambda url: engine)
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    reconcile_sends.main(["--org", ORG])
    assert capsys.readouterr().out.strip() == "refused=1"
