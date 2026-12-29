"""One org with a row in every table that expiry may delete from. Synthetic data only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select

from app.db.models import (
    AuditLog,
    Contact,
    Document,
    DraftRecord,
    Extraction,
    KbChunk,
    KbDocument,
    Message,
    MessageAttachment,
    TriageStep,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
ORG_MODELS = (
    Message,
    DraftRecord,
    Document,
    MessageAttachment,
    Extraction,
    Contact,
    KbDocument,
    KbChunk,
    TriageStep,
)


def fill_org(session, org_id: str) -> None:
    message = Message(
        org_id=org_id,
        provider="demo",
        provider_id=str(uuid.uuid4()),
        thread_id="t",
        sender="visitor@example.com",
        subject="s",
        body="b",
        received_at=NOW,
    )
    document = Document(
        org_id=org_id, sha256="0" * 64, content_type="application/pdf", size_bytes=1, content=b"x"
    )
    kb_document = KbDocument(org_id=org_id, source="faq.md", sha256="0" * 64)
    session.add_all([message, document, kb_document])
    session.flush()
    draft = DraftRecord(
        org_id=org_id,
        message_id=message.id,
        status="pending",
        body="hello",
        original_body="hello",
        category="other",
        category_confidence=1.0,
        urgency="low",
        auto_send_allowed=False,
        model="m",
    )
    extraction = Extraction(
        org_id=org_id, document_id=document.id, status="needs_review", doc_type="invoice", ocr_engine="e"
    )
    contact = Contact(org_id=org_id, email="visitor@example.com")
    session.add_all(
        [
            draft,
            extraction,
            contact,
            TriageStep(
                org_id=org_id,
                message_id=message.id,
                step="classify",
                key_hash="0" * 64,
                output={},
                model="m",
            ),
            MessageAttachment(
                org_id=org_id, message_id=message.id, document_id=document.id, filename="a.pdf"
            ),
            KbChunk(
                org_id=org_id,
                document_id=kb_document.id,
                position=0,
                text="t",
                embedding=[1.0],
                embedding_model="m",
            ),
        ]
    )
    session.flush()
    # Audit rows with no `org_id`, as before migration 0010: expiry must still find them, by the
    # object they name or by the payload.
    for entity in (
        f"message:{message.id}",
        f"draft:{draft.id}",
        f"document:{document.id}",
        f"extraction:{extraction.id}",
        f"contact:{contact.id}",
        f"kb_document:{kb_document.id}",
        f"org:{org_id}",
    ):
        session.add(AuditLog(actor="t", action="t.object", entity=entity, payload={"text": "synthetic"}))
    session.add(AuditLog(actor="t", action="t.org", entity="other:1", payload={"org_id": org_id}))
    session.commit()


def org_rows(session, org_id: str) -> dict[str, int]:
    return {
        m.__tablename__: session.scalar(select(func.count()).select_from(m).where(m.org_id == org_id))
        for m in ORG_MODELS
    }


def audit_ids(session) -> set[uuid.UUID]:
    return set(session.scalars(select(AuditLog.id).where(AuditLog.action != "demo.purge")))
