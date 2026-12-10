"""Read stored documents with OCR and store their fields (task 1.6a, ADR 0008).

The document is loaded and that transaction is ended before OCR starts, so no transaction is open
while OCR runs. The result and its audit row commit together. The unique key on `document_id` lets
only one extraction exist per document: a run that loses that race stores nothing.

Audit rows carry ids, codes and counts. Field values never enter them.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Document, Extraction
from app.domain.extraction import ExtractionStatus, Issue, status_for, validate_document
from app.domain.fields import empty_document, parse_document
from app.domain.ids import is_valid_org_id
from app.domain.ocr import DocumentUnreadable, OcrBackend, OcrUnavailable

ACTOR = "system:extraction"


@dataclass(frozen=True)
class ExtractionSummary:
    validated: int = 0
    needs_review: int = 0
    skipped: int = 0  # another run extracted it meanwhile
    failed: int = 0  # unexpected error; the next run tries again


def _existing(session: Session, org_id: str, document_id: uuid.UUID) -> uuid.UUID | None:
    return session.scalar(
        select(Extraction.id).where(Extraction.org_id == org_id, Extraction.document_id == document_id)
    )


def extract_document(
    session: Session, backend: OcrBackend, *, org_id: str, document_id: uuid.UUID
) -> Extraction | None:
    """Extract one document of this org. None if it already has an extraction. Commits.

    A document that cannot be read still gets an extraction, with no values and the reason as an
    issue, so a human sees it. OcrUnavailable and unexpected errors propagate; nothing is stored.
    """
    row = session.execute(
        select(Document.content, Document.content_type).where(
            Document.id == document_id, Document.org_id == org_id
        )
    ).one_or_none()
    if row is None:
        raise LookupError("document not found")
    done = _existing(session, org_id, document_id)
    session.commit()  # OCR can take a minute: hold no transaction meanwhile
    if done:
        return None

    started = time.monotonic()
    pages = 0
    try:
        result = backend.read(row.content, row.content_type)
        parsed, engine, pages = parse_document(result.pages), result.engine, len(result.pages)
        issues = validate_document(
            parsed.doc_type, list(parsed.fields), doc_type_certain=parsed.doc_type_certain
        )
        problems, status = list(issues.issues), status_for(issues)
    except DocumentUnreadable as exc:
        parsed, engine = empty_document(), backend.name
        problems, status = [Issue("document", exc.code.value)], ExtractionStatus.NEEDS_REVIEW
    latency_ms = int((time.monotonic() - started) * 1000)

    fields = [asdict(f) for f in parsed.fields]
    extraction = Extraction(
        org_id=org_id,
        document_id=document_id,
        status=status.value,
        doc_type=parsed.doc_type.value,
        fields=fields,
        original_fields=fields,
        issues=[asdict(i) for i in problems],
        ocr_engine=engine,
        version=1,
    )
    try:
        with session.begin_nested():
            session.add(extraction)
            session.flush()
    except IntegrityError:
        # Lost the race only if the row now exists; any other constraint failure is a real error.
        if _existing(session, org_id, document_id) is None:
            raise
        session.rollback()
        return None
    record(
        session,
        actor=ACTOR,
        action="extraction.create",
        entity=f"extraction:{extraction.id}",
        refs={
            "org_id": org_id,
            "extraction_id": extraction.id,
            "document_id": document_id,
            "status": status.value,
            "doc_type": parsed.doc_type.value,
            "pages": pages,
            "issues": [f"{i.field}:{i.problem}" for i in problems],
        },
        model=engine,
        latency_ms=latency_ms,
    )
    session.commit()
    return extraction


def _record_failure(session: Session, org_id: str, document_id: uuid.UUID, exc: Exception) -> None:
    session.rollback()
    record(
        session,
        actor=ACTOR,
        action="extraction.failed",
        entity=f"document:{document_id}",
        # The type only: an error message could quote the document.
        refs={"org_id": org_id, "document_id": document_id, "error": type(exc).__name__},
    )
    session.commit()


def extract_new(session: Session, backend: OcrBackend, *, org_id: str) -> ExtractionSummary:
    """Extract every document of the org that has no extraction yet, oldest first.

    One failing document never blocks the others. OcrUnavailable is audited and re-raised, because
    every other document would fail the same way.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    ids = session.scalars(
        select(Document.id)
        .outerjoin(Extraction, Extraction.document_id == Document.id)
        .where(Document.org_id == org_id, Extraction.id.is_(None))
        .order_by(Document.created_at, Document.id)
    ).all()
    counts = {"validated": 0, "needs_review": 0, "skipped": 0, "failed": 0}
    for document_id in ids:
        try:
            extraction = extract_document(session, backend, org_id=org_id, document_id=document_id)
        except OcrUnavailable as exc:
            _record_failure(session, org_id, document_id, exc)
            raise
        except Exception as exc:
            _record_failure(session, org_id, document_id, exc)
            counts["failed"] += 1
            continue
        counts["skipped" if extraction is None else extraction.status] += 1
    return ExtractionSummary(**counts)
