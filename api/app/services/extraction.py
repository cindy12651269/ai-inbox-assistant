"""Read stored documents with OCR and store their fields (task 1.6a, ADR 0008).

The document is loaded and that transaction is ended before OCR starts, so no transaction is open
while OCR runs. Each model call of a vision backend is audited in its own commit as soon as it ends: it
was made (and maybe billed) whatever happens next. The result and its audit row commit together. The
unique key on `document_id` lets only one extraction exist per document: a run that loses that race
stores nothing.

Audit rows carry ids, codes and counts. Field values never enter them.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import AuditLog, Document, Extraction
from app.domain.cross_check import UNREADABLE, disagreements
from app.domain.extraction import (
    MAX_FAILURES,
    REPEATED_FAILURE,
    ExtractionStatus,
    Issue,
    ValidationResult,
    status_for,
    validate_document,
)
from app.domain.fields import ParsedDocument, empty_document, parse_document
from app.domain.ids import is_valid_org_id
from app.domain.ocr import DocumentUnreadable, ModelCall, OcrBackend, OcrUnavailable, OnCall, ignore_call
from app.ocr.errors import error_detail
from app.services.extraction_push import queue_push

ACTOR = "system:extraction"


@dataclass(frozen=True)
class ExtractionSummary:
    validated: int = 0
    needs_review: int = 0
    skipped: int = 0  # another run extracted it meanwhile
    failed: int = 0  # unexpected error; the next run tries again, until MAX_FAILURES
    given_up: int = 0  # the MAX_FAILURES-th error: now `needs_review` with `repeated_failure`


@dataclass(frozen=True)
class Reading:
    """What one document gave: the parsed fields, the issues and the resulting status."""

    parsed: ParsedDocument
    engine: str
    pages: int
    issues: tuple[Issue, ...]
    status: ExtractionStatus


def read_document(
    backend: OcrBackend,
    content: bytes,
    content_type: str,
    on_call: OnCall = ignore_call,
    cross_check_with: OcrBackend | None = None,
) -> Reading:
    """OCR, field parsing and validation, with no database. The OCR eval uses it too, so it measures
    what production does. OcrUnavailable and unexpected errors propagate.

    With `cross_check_with`, a second backend reads the document as well and every field it reads
    differently becomes a blocking `backends_disagree` issue (ADR 0024). The values stay the first
    backend's. If the first backend cannot read the document the second is not asked."""
    reading = _read_one(backend, content, content_type, on_call)
    if cross_check_with is None or any(i.field == "document" for i in reading.issues):
        return reading
    other = _read_one(cross_check_with, content, content_type, on_call)
    if any(i.field == "document" for i in other.issues):
        extra = (Issue("document", UNREADABLE),)
    else:
        extra = disagreements(reading.parsed, other.parsed)
    issues = (*reading.issues, *extra)
    engine = f"{reading.engine} + {other.engine}"[:128]  # extractions.ocr_engine is 128 characters
    status = ExtractionStatus.NEEDS_REVIEW if issues else reading.status
    return Reading(reading.parsed, engine, reading.pages, issues, status)


def _read_one(backend: OcrBackend, content: bytes, content_type: str, on_call: OnCall) -> Reading:
    try:
        result = backend.read(content, content_type, on_call)
    except DocumentUnreadable as exc:
        issue = Issue("document", exc.code.value)
        return Reading(empty_document(), backend.name, 0, (issue,), ExtractionStatus.NEEDS_REVIEW)
    parsed = parse_document(result.pages)
    checked = validate_document(
        parsed.doc_type, list(parsed.fields), doc_type_certain=parsed.doc_type_certain
    )
    if result.doubtful:
        checked = ValidationResult((*checked.issues, Issue("text", "low_confidence")))
    return Reading(parsed, result.engine, len(result.pages), checked.issues, status_for(checked))


def record_model_call(session: Session, call: ModelCall, *, entity: str, org_id: str) -> None:
    """One `llm.call` audit row. The caller commits."""
    record(
        session,
        actor=ACTOR,
        action="llm.call",
        entity=entity,
        model=call.model,
        tokens=call.total_tokens,
        cost_usd=call.cost_usd,
        latency_ms=call.latency_ms,
        refs={
            "org_id": org_id,
            "step": "vision_ocr",
            **({"provider": call.provider} if call.provider else {}),
            "page": call.page,
            "valid": call.valid,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            **({"error": call.error} if call.error else {}),
        },
    )


def _existing(session: Session, org_id: str, document_id: uuid.UUID) -> uuid.UUID | None:
    return session.scalar(
        select(Extraction.id).where(Extraction.org_id == org_id, Extraction.document_id == document_id)
    )


def extract_document(
    session: Session,
    backend: OcrBackend,
    *,
    org_id: str,
    document_id: uuid.UUID,
    cross_check_with: OcrBackend | None = None,
    push: bool = False,
) -> Extraction | None:
    """Extract one document of this org. None if it already has an extraction. Commits.
    With `push`, a validated one is queued for the org's webhook in the same transaction (ADR 0042).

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

    def audit(call: ModelCall) -> None:
        record_model_call(session, call, entity=f"document:{document_id}", org_id=org_id)
        session.commit()

    started = time.monotonic()
    reading = read_document(backend, row.content, row.content_type, audit, cross_check_with)
    latency_ms = int((time.monotonic() - started) * 1000)
    parsed, engine, status = reading.parsed, reading.engine, reading.status

    fields = [asdict(f) for f in parsed.fields]
    extraction = Extraction(
        org_id=org_id,
        document_id=document_id,
        status=status.value,
        doc_type=parsed.doc_type.value,
        fields=fields,
        original_fields=fields,
        issues=[asdict(i) for i in reading.issues],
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
    pushed = push and queue_push(
        session,
        org_id=org_id,
        extraction_id=extraction.id,
        version=extraction.version,
        status=extraction.status,
        now=datetime.now(UTC),
    )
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
            "pages": reading.pages,
            "issues": [f"{i.field}:{i.problem}" for i in reading.issues],
            **({"push_queued": True} if pushed else {}),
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
        # The type, and for an HTTP error its status and 200 masked characters (`error_detail`):
        # any other message could quote the document.
        refs={"org_id": org_id, "document_id": document_id, "error": error_detail(exc)},
    )
    session.commit()


def _failure_count(session: Session, document_id: uuid.UUID) -> int:
    """Unexpected errors audited for this document. A missing OCR program is the machine's fault,
    not the document's, so it does not count."""
    rows = session.scalars(
        select(AuditLog.payload).where(
            AuditLog.action == "extraction.failed", AuditLog.entity == f"document:{document_id}"
        )
    )
    return sum(1 for payload in rows if (payload or {}).get("error") != OcrUnavailable.__name__)


def _give_up(
    session: Session, backend: OcrBackend, org_id: str, document_id: uuid.UUID, failures: int
) -> bool:
    """Move a document that failed `failures` times to `needs_review` with the reason
    `repeated_failure`, so that it is not retried forever. Commits. False if an extraction exists."""
    empty = empty_document()
    fields = [asdict(f) for f in empty.fields]
    extraction = Extraction(
        org_id=org_id,
        document_id=document_id,
        status=ExtractionStatus.NEEDS_REVIEW.value,
        doc_type=empty.doc_type.value,
        fields=fields,
        original_fields=fields,
        issues=[asdict(Issue("document", REPEATED_FAILURE))],
        ocr_engine=backend.name,
        version=1,
    )
    try:
        with session.begin_nested():
            session.add(extraction)
            session.flush()
    except IntegrityError:
        if _existing(session, org_id, document_id) is None:
            raise
        session.rollback()
        return False
    record(
        session,
        actor=ACTOR,
        action="extraction.repeated_failure",
        entity=f"extraction:{extraction.id}",
        refs={
            "org_id": org_id,
            "extraction_id": extraction.id,
            "document_id": document_id,
            "failures": failures,
            "from_status": "none",
            "to_status": ExtractionStatus.NEEDS_REVIEW.value,
            "reason": REPEATED_FAILURE,
        },
        model=backend.name,
    )
    session.commit()
    return True


def extract_new(
    session: Session,
    backend: OcrBackend,
    *,
    org_id: str,
    cross_check_with: OcrBackend | None = None,
    push: bool = False,
) -> ExtractionSummary:
    """Extract every document of the org that has no extraction yet, oldest first.

    One failing document never blocks the others. OcrUnavailable is audited and re-raised, because
    every other document would fail the same way. A document that fails MAX_FAILURES times is not
    tried again: it becomes a `needs_review` extraction with the issue `repeated_failure` (ADR 0008).
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    ids = session.scalars(
        select(Document.id)
        .outerjoin(Extraction, Extraction.document_id == Document.id)
        .where(Document.org_id == org_id, Extraction.id.is_(None))
        .order_by(Document.created_at, Document.id)
    ).all()
    counts = {"validated": 0, "needs_review": 0, "skipped": 0, "failed": 0, "given_up": 0}
    for document_id in ids:
        try:
            extraction = extract_document(
                session,
                backend,
                org_id=org_id,
                document_id=document_id,
                cross_check_with=cross_check_with,
                push=push,
            )
        except OcrUnavailable as exc:
            _record_failure(session, org_id, document_id, exc)
            raise
        except Exception as exc:
            _record_failure(session, org_id, document_id, exc)
            failures = _failure_count(session, document_id)
            if failures >= MAX_FAILURES and _give_up(session, backend, org_id, document_id, failures):
                counts["given_up"] += 1
            else:
                counts["failed"] += 1
            continue
        counts["skipped" if extraction is None else extraction.status] += 1
    return ExtractionSummary(**counts)
