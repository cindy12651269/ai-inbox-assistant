"""Human review of extractions: approve, correct, reject, reopen, and reading the document
(task 1.6a, ADR 0009, ADR 0013).

The same rules as draft review (`services.review`): every write is an optimistic-lock UPDATE on
id, org, version and status, so of two reviewers exactly one changes the row. A repeat of what
already happened is a no-op, anything else that comes too late is a conflict, and an extraction of
another org is "not found". Each function commits.

Audit rows name the corrected fields, never their old or new values. Nothing here reaches the send
layer or touches a draft.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import AuditLog, Document, Extraction
from app.domain.documents import MAX_DOCUMENT_BYTES, download_type
from app.domain.drafts import MAX_REJECTION_REASON, is_reviewer
from app.domain.extraction import DocType, ExtractedField, ExtractionStatus, Issue
from app.domain.extraction_review import (
    Correction,
    InvalidCorrection,
    ReviewAction,
    ReviewNotAllowed,
    apply_corrections,
    blocking,
    review_target,
)
from app.services.extraction_push import queue_push
from app.services.review import Conflict, InvalidInput, NotFound


class BlockingIssues(Exception):
    """These issues need a correction before the extraction can be approved. Nothing was changed."""

    def __init__(self, issues: list[Issue]):
        super().__init__("correct the blocking issues first")
        self.issues = issues


class DocumentTooLarge(Exception):
    """The stored file is over the size limit. Its content was not loaded."""


@dataclass(frozen=True)
class DocumentFile:
    document_id: uuid.UUID
    content_type: str  # safe to serve: see `download_type`
    extension: str
    content: bytes


@dataclass(frozen=True)
class ExtractionReviewResult:
    extraction: Extraction
    changed: bool  # False for an idempotent repeat


def load_extraction(session: Session, org_id: str, extraction_id: uuid.UUID) -> Extraction:
    extraction = session.scalar(
        select(Extraction)
        .where(Extraction.id == extraction_id, Extraction.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    if extraction is None:
        raise NotFound("extraction not found")
    return extraction


def stored_issues(extraction: Extraction) -> list[Issue]:
    return [Issue(i["field"], i["problem"]) for i in extraction.issues]


def _fields(stored: list[dict[str, Any]]) -> list[ExtractedField]:
    return [ExtractedField(**f) for f in stored]


def _doc_type_was_corrected(session: Session, extraction_id: uuid.UUID) -> bool:
    """Whether the correction changed the document type. Only the audit row records it: the old
    type is overwritten. With no row to tell, assume it did, so a repeat is not claimed."""
    row = session.scalar(
        select(AuditLog).where(
            AuditLog.action == f"extraction.{ReviewAction.CORRECT.value}",
            AuditLog.entity == f"extraction:{extraction_id}",
        )
    )
    return row is None or "doc_type" in row.payload["corrected_fields"]


def _check(
    extraction: Extraction, action: ReviewAction, reviewer: str, expected_version: int
) -> ExtractionStatus:
    if extraction.version != expected_version:
        raise Conflict(f"extraction changed (version {extraction.version}, expected {expected_version})")
    try:
        return review_target(ExtractionStatus(extraction.status), action, reviewer)
    except ReviewNotAllowed as exc:
        raise Conflict(str(exc)) from exc


def _write(
    session: Session,
    extraction: Extraction,
    action: ReviewAction,
    target: ExtractionStatus,
    reviewer: str,
    now: datetime,
    is_repeat: Callable[[Extraction], bool],
    *,
    values: dict[str, Any] | None = None,
    refs: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    push: bool = False,
) -> ExtractionReviewResult:
    """Write the change, its audit row and with `push` its delivery (ADR 0042) in one transaction, or
    settle a lost race."""
    org_id, extraction_id = extraction.org_id, extraction.id
    from_status, version = extraction.status, extraction.version
    result = session.execute(
        update(Extraction)
        .where(
            Extraction.id == extraction_id,
            Extraction.org_id == org_id,
            Extraction.version == version,
            Extraction.status == from_status,
        )
        .values(
            status=target.value,
            version=version + 1,
            reviewed_by=reviewer,
            reviewed_at=now,
            **(values or {}),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        session.rollback()
        current = load_extraction(session, org_id, extraction_id)
        if is_repeat(current):
            return ExtractionReviewResult(current, False)
        raise Conflict("extraction changed meanwhile; reload it")
    pushed = push and queue_push(
        session, org_id=org_id, extraction_id=extraction_id, version=version + 1, status=target.value, now=now
    )
    record(
        session,
        actor=reviewer,
        action=f"extraction.{action.value}",
        entity=f"extraction:{extraction_id}",
        payload=payload,
        refs={
            "org_id": org_id,
            "extraction_id": extraction_id,
            "document_id": extraction.document_id,
            "from_status": from_status,
            "to_status": target.value,
            "version": version + 1,
            **({"push_queued": True} if pushed else {}),
            **(refs or {}),
        },
    )
    session.commit()
    return ExtractionReviewResult(load_extraction(session, org_id, extraction_id), True)


def _codes(issues: list[Issue] | tuple[Issue, ...]) -> list[str]:
    return [f"{i.field}:{i.problem}" for i in issues]


def approve(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    now: datetime,
    push: bool = False,
) -> ExtractionReviewResult:
    """Accept the fields as they are. Low confidence is fine; a blocking issue is not."""
    extraction = load_extraction(session, org_id, extraction_id)

    def is_repeat(x: Extraction) -> bool:
        return x.status == ExtractionStatus.APPROVED

    if is_repeat(extraction):
        return ExtractionReviewResult(extraction, False)
    target = _check(extraction, ReviewAction.APPROVE, reviewer, expected_version)
    issues = stored_issues(extraction)
    if blockers := blocking(issues):
        raise BlockingIssues(blockers)
    return _write(
        session,
        extraction,
        ReviewAction.APPROVE,
        target,
        reviewer,
        now,
        is_repeat,
        refs={"issues": _codes(issues)},
        push=push,
    )


def correct(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    fields: Mapping[str, str | None],
    doc_type: DocType | None,
    now: datetime,
    push: bool = False,
) -> ExtractionReviewResult:
    """Fix fields (and the document type) and approve. The result is validated again, and any
    blocking issue left refuses the whole correction. `original_fields` is never changed."""
    extraction = load_extraction(session, org_id, extraction_id)

    def corrected(x: Extraction, stored: list[dict[str, Any]]) -> Correction:
        return apply_corrections(
            DocType(x.doc_type),
            _fields(stored),
            fields,
            new_doc_type=doc_type,
            doc_type_certain=Issue("doc_type", "low_confidence") not in stored_issues(x),
        )

    def is_repeat(x: Extraction) -> bool:
        if x.status != ExtractionStatus.CORRECTED or doc_type not in (None, DocType(x.doc_type)):
            return False
        # A request without doc_type does not ask for the type change the first one made.
        if doc_type is None and _doc_type_was_corrected(session, x.id):
            return False
        try:
            return list(corrected(x, x.original_fields).fields) == _fields(x.fields)
        except InvalidCorrection:
            return False

    if is_repeat(extraction):
        return ExtractionReviewResult(extraction, False)
    target = _check(extraction, ReviewAction.CORRECT, reviewer, expected_version)
    try:
        result = corrected(extraction, extraction.fields)
    except InvalidCorrection as exc:
        raise InvalidInput(str(exc)) from exc
    if not result.changed:
        raise InvalidInput("nothing was changed; use approve")
    if blockers := blocking(result.issues):
        raise BlockingIssues(blockers)
    return _write(
        session,
        extraction,
        ReviewAction.CORRECT,
        target,
        reviewer,
        now,
        is_repeat,
        values={
            "doc_type": result.doc_type.value,
            "fields": [asdict(f) for f in result.fields],
            "issues": [asdict(i) for i in result.issues],
        },
        refs={"corrected_fields": list(result.changed), "issues": _codes(result.issues)},
        push=push,
    )


def reject(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    reason: str,
    now: datetime,
) -> ExtractionReviewResult:
    """Reject the extraction. The reason is stored as typed; its audit copy is masked."""
    extraction = load_extraction(session, org_id, extraction_id)

    def is_repeat(x: Extraction) -> bool:
        return x.status == ExtractionStatus.REJECTED

    if is_repeat(extraction):
        return ExtractionReviewResult(extraction, False)
    target = _check(extraction, ReviewAction.REJECT, reviewer, expected_version)
    if not reason.strip():
        raise InvalidInput("rejecting requires a reason")
    if len(reason) > MAX_REJECTION_REASON:
        raise InvalidInput(f"the reason must be at most {MAX_REJECTION_REASON} characters")
    if "\x00" in reason:  # Postgres cannot store it
        raise InvalidInput("the reason contains characters that are not allowed")
    return _write(
        session,
        extraction,
        ReviewAction.REJECT,
        target,
        reviewer,
        now,
        is_repeat,
        values={"rejection_reason": reason},
        payload={"reason": reason},
    )


def reopen(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    now: datetime,
) -> ExtractionReviewResult:
    """Put a `validated` extraction into the review queue. Its fields and issues stay as they are."""
    extraction = load_extraction(session, org_id, extraction_id)

    def is_repeat(x: Extraction) -> bool:
        # Every other row in the queue has no reviewer: only a reopen leaves one there.
        return x.status == ExtractionStatus.NEEDS_REVIEW and x.reviewed_by is not None

    if is_repeat(extraction):
        return ExtractionReviewResult(extraction, False)
    target = _check(extraction, ReviewAction.REOPEN, reviewer, expected_version)
    return _write(
        session,
        extraction,
        ReviewAction.REOPEN,
        target,
        reviewer,
        now,
        is_repeat,
        refs={"from_version": extraction.version},
    )


def read_document(session: Session, *, org_id: str, extraction_id: uuid.UUID, reviewer: str) -> DocumentFile:
    """The file behind an extraction. The download is audited and committed before the bytes are
    handed out, so no file leaves without a record."""
    if not is_reviewer(reviewer):
        raise NotFound("extraction not found")
    extraction = load_extraction(session, org_id, extraction_id)
    where = (Document.id == extraction.document_id, Document.org_id == org_id)
    meta = session.execute(select(Document.content_type, Document.size_bytes).where(*where)).one_or_none()
    if meta is None:
        raise NotFound("document not found")
    if meta.size_bytes > MAX_DOCUMENT_BYTES:
        raise DocumentTooLarge("the document is too large to download")
    content = session.scalars(select(Document.content).where(*where)).one()
    content_type, extension = download_type(meta.content_type)
    document_id = extraction.document_id
    record(
        session,
        actor=reviewer,
        action="document.download",
        entity=f"document:{document_id}",
        refs={
            "org_id": org_id,
            "extraction_id": extraction_id,
            "document_id": document_id,
            "content_type": content_type,
            "size_bytes": meta.size_bytes,
        },
    )
    session.commit()
    return DocumentFile(document_id, content_type, extension, content)
