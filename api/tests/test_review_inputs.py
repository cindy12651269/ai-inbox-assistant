"""Inputs the send layer relies on: Message-ID at ingest, draft fields from triage, seeded consent."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import AuditLog, Contact, DraftRecord, Message
from app.domain.mail import InboundMessage
from app.flow.defaults import default_deps
from app.mail.fake import FakeMailProvider
from app.services.ingest import fetch_and_store
from app.services.triage import triage_new
from tests.stubs import StaticKnowledgeBase

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _inbound(n: int, rfc: str | None) -> InboundMessage:
    return InboundMessage(
        provider_id=f"p{n}",
        thread_id=f"t{n}",
        sender="a@example.com",
        subject="s",
        body="b",
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
        rfc_message_id=rfc,
    )


def test_ingest_stores_the_message_id_header_only_when_it_fits(session):
    provider = FakeMailProvider(
        messages=[_inbound(1, "<ok@mail.example.com>"), _inbound(2, "<" + "x" * 600 + ">"), _inbound(3, None)]
    )
    fetch_and_store(session, provider, org_id="acme", since=EPOCH)
    stored = {m.provider_id: m.rfc_message_id for m in session.scalars(select(Message))}
    assert stored == {"p1": "<ok@mail.example.com>", "p2": None, "p3": None}


def test_triage_stores_original_body_retrieved_ids_and_cited_text(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    triage_new(session, default_deps(kb=StaticKnowledgeBase()), org_id="demo")
    drafts = list(session.scalars(select(DraftRecord)))
    assert drafts
    for d in drafts:
        assert d.original_body == d.body and d.version == 1 and d.flag_acks == []
        assert {c["id"] for c in d.citations} <= set(d.retrieved_passage_ids)
        assert all(c.get("text") for c in d.citations)


def test_seed_contacts_gives_consent_except_two_and_audits_without_addresses(session):
    from app.cli.seed_demo import NO_CONSENT, OPTED_OUT, seed_contacts

    seed_contacts(session, "demo")
    seed_contacts(session, "demo")  # idempotent
    from app.mail.fixtures import SEED_EMAILS

    n = len({e.message.sender.lower() for e in SEED_EMAILS})
    contacts = {c.email: c for c in session.scalars(select(Contact))}
    assert len(contacts) == n
    assert contacts[NO_CONSENT].consents == []
    assert contacts[OPTED_OUT].opted_out
    assert sum(c.consents == ["email"] and not c.opted_out for c in contacts.values()) == n - 2
    rows = list(session.scalars(select(AuditLog).where(AuditLog.action.like("contact.%"))))
    assert len(rows) == 2 * n and all("@" not in str(r.payload) for r in rows)
