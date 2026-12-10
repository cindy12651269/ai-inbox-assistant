"""Builders for review and send tests: an org's message, its draft and the sender's contact."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditLog, Contact, Document, DraftRecord, Extraction, Message, MessageAttachment

ORG = "acme"
OTHER_ORG = "globex"
REVIEWER = "reviewer:ana"
OTHER_REVIEWER = "reviewer:ben"
SENDER = "maria.lopez@example.com"
# A Wednesday, 10:00 UTC: outside the default quiet hours (21:00-08:00).
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
CLEAN_BODY = "Thanks for your message, our team has noted it."


def add_contact(
    session: Session,
    *,
    org_id: str = ORG,
    email: str = SENDER,
    consents: Iterable[str] = ("email",),
    opted_out: bool = False,
    timezone: str = "UTC",
) -> Contact:
    contact = session.scalar(select(Contact).where(Contact.org_id == org_id, Contact.email == email.lower()))
    if contact is None:
        contact = Contact(org_id=org_id, email=email.lower())
        session.add(contact)
    contact.consents, contact.opted_out, contact.timezone = list(consents), opted_out, timezone
    contact.updated_at = NOW
    session.commit()
    return contact


def add_draft(
    session: Session,
    *,
    org_id: str = ORG,
    sender: str = SENDER,
    body: str = CLEAN_BODY,
    flags: Iterable[str] = (),
    category: str = "other",
    retrieved: Iterable[str] = ("kb-1",),
    cited: Iterable[str] = ("kb-1",),
    contact: bool = True,
    created_at: datetime | None = None,
    status: str = "pending",
    **draft_fields,
) -> DraftRecord:
    n = uuid.uuid4().hex[:8]
    message = Message(
        org_id=org_id,
        provider="fake",
        provider_id=f"p-{n}",
        thread_id=f"thread-{n}",
        sender=sender,
        subject="Question about my order",
        body="Hello, where is my order?",
        received_at=NOW,
        rfc_message_id=f"<in-{n}@mail.example.com>",
        triage_status="drafted",
    )
    session.add(message)
    session.flush()
    draft = DraftRecord(
        org_id=org_id,
        message_id=message.id,
        status=status,
        body=body,
        original_body=body,
        category=category,
        category_confidence=0.9,
        urgency="normal",
        citations=[{"id": c, "source": "kb/faq.md", "text": "Orders ship in 3 days."} for c in cited],
        retrieved_passage_ids=list(retrieved),
        guardrail_flags=list(flags),
        guardrail_reasons=[f"{f}: reason" for f in flags],
        auto_send_allowed=not list(flags),
        model="keyword-baseline-v1",
        flag_acks=[],
        version=1,
        created_at=created_at or NOW,
        **draft_fields,
    )
    session.add(draft)
    session.commit()
    if contact:
        add_contact(session, org_id=org_id, email=sender)
    return draft


def audit_rows(session: Session, action: str | None = None) -> list[AuditLog]:
    query = select(AuditLog).order_by(AuditLog.created_at)
    if action:
        query = query.where(AuditLog.action == action)
    return list(session.scalars(query))


def reload(session: Session, draft_id) -> DraftRecord:
    session.expire_all()
    return session.get(DraftRecord, draft_id)


FIELD_VALUES = {
    "vendor": "Acme Supplies",
    "document_number": "INV-2026-1107",
    "issue_date": "2026-11-09",
    "due_date": "2026-12-09",
    "total": "1240.00",
    "currency": "USD",
}


def add_extraction(
    session: Session,
    *,
    org_id: str = ORG,
    status: str = "needs_review",
    doc_type: str = "invoice",
    values: dict[str, str | None] | None = None,
    issues: Iterable[tuple[str, str]] = (("total", "low_confidence"),),
    created_at: datetime | None = None,
) -> Extraction:
    """An extraction with its document and the message that carried it."""
    n = uuid.uuid4().hex
    message = Message(
        org_id=org_id,
        provider="fake",
        provider_id=f"p-{n}",
        thread_id=f"t-{n}",
        sender=SENDER,
        subject="Invoice",
        body="Please find our invoice attached.",
        received_at=NOW,
    )
    document = Document(
        org_id=org_id, sha256=n * 2, content_type="application/pdf", size_bytes=4, content=b"%PDF"
    )
    session.add_all([message, document])
    session.flush()
    session.add(
        MessageAttachment(
            org_id=org_id, message_id=message.id, document_id=document.id, filename="invoice.pdf"
        )
    )
    fields = [
        {"name": k, "value": v, "confidence": 0.9 if v else 0.0, "page": 1 if v else None}
        for k, v in {**FIELD_VALUES, **(values or {})}.items()
    ]
    extraction = Extraction(
        org_id=org_id,
        document_id=document.id,
        status=status,
        doc_type=doc_type,
        fields=fields,
        original_fields=fields,
        issues=[{"field": f, "problem": p} for f, p in issues],
        ocr_engine="fake 1",
        version=1,
        created_at=created_at or NOW,
    )
    session.add(extraction)
    session.commit()
    return extraction
