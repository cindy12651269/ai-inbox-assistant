"""Extraction review API (task 1.6a): list, read, approve, correct, reject, reopen, and download
the document.

The same rules as the draft review API: signed-in reviewer (fails closed), scoped to the
reviewer's org (404 otherwise), `expected_version` on every change.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ClockDep, ReviewerDep, SessionDep, TokenFirstRoute
from app.api.paging import MAX_PAGE, after, encode_cursor
from app.db.models import Extraction, MessageAttachment
from app.domain.drafts import MAX_REJECTION_REASON
from app.domain.extraction import DocType, ExtractionStatus, Issue
from app.domain.fields import MAX_VALUE_CHARS
from app.services import extraction_review as service
from app.services.review import Conflict, InvalidInput, NotFound, utc

router = APIRouter(prefix="/extractions", tags=["extractions"], route_class=TokenFirstRoute)

FieldName = Literal["vendor", "document_number", "issue_date", "due_date", "total", "currency"]
FieldValue = Annotated[str, Field(max_length=MAX_VALUE_CHARS)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class ApproveIn(_In):
    pass


class CorrectIn(_In):
    # Only the fields to change. null clears a value.
    fields: dict[FieldName, FieldValue | None] = Field(default_factory=dict)
    doc_type: Literal["invoice", "quote"] | None = None


class RejectIn(_In):
    reason: str = Field(min_length=1, max_length=MAX_REJECTION_REASON)


class ReopenIn(_In):
    pass


class FieldOut(BaseModel):
    name: str
    value: str | None
    confidence: float
    page: int | None


class IssueOut(BaseModel):
    field: str
    problem: str
    blocking: bool  # True: correct it before approval


class SourceOut(BaseModel):
    message_id: uuid.UUID
    filename: str


class ExtractionSummary(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    status: str
    version: int
    doc_type: str
    issues: list[IssueOut]
    created_at: datetime


class ExtractionDetail(ExtractionSummary):
    fields: list[FieldOut]
    original_fields: list[FieldOut]
    ocr_engine: str
    reviewed_by: str | None
    reviewed_at: datetime | None
    rejection_reason: str | None
    sources: list[SourceOut]


class ExtractionPage(BaseModel):
    items: list[ExtractionSummary]
    next_cursor: str | None


class ReviewOut(BaseModel):
    changed: bool
    extraction: ExtractionDetail


def _issues(issues: list[Issue]) -> list[IssueOut]:
    return [IssueOut(field=i.field, problem=i.problem, blocking=i.blocking) for i in issues]


def _summary(x: Extraction) -> ExtractionSummary:
    return ExtractionSummary(
        id=x.id,
        document_id=x.document_id,
        status=x.status,
        version=x.version,
        doc_type=x.doc_type,
        issues=_issues(service.stored_issues(x)),
        created_at=utc(x.created_at),
    )


def _detail(session: Session, x: Extraction) -> ExtractionDetail:
    sources = session.execute(
        select(MessageAttachment.message_id, MessageAttachment.filename)
        .where(MessageAttachment.document_id == x.document_id, MessageAttachment.org_id == x.org_id)
        .order_by(MessageAttachment.created_at, MessageAttachment.id)
    )
    return ExtractionDetail(
        **_summary(x).model_dump(),
        fields=x.fields,
        original_fields=x.original_fields,
        ocr_engine=x.ocr_engine,
        reviewed_by=x.reviewed_by,
        reviewed_at=utc(x.reviewed_at),
        rejection_reason=x.rejection_reason,
        sources=[SourceOut(message_id=m, filename=f) for m, f in sources],
    )


def _review(session: Session, call: Callable[[], service.ExtractionReviewResult]) -> ReviewOut:
    """Run a review and map its errors to HTTP status codes."""
    try:
        result = call()
    except NotFound as exc:
        raise HTTPException(404, "extraction not found") from exc
    except service.BlockingIssues as exc:
        issues = [i.model_dump() for i in _issues(exc.issues)]
        raise HTTPException(422, {"error": "blocking_issues", "issues": issues}) from exc
    except InvalidInput as exc:
        raise HTTPException(422, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return ReviewOut(changed=result.changed, extraction=_detail(session, result.extraction))


@router.get("", response_model=ExtractionPage)
def list_extractions(
    session: SessionDep,
    reviewer: ReviewerDep,
    status: ExtractionStatus = ExtractionStatus.NEEDS_REVIEW,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    cursor: str | None = None,
) -> ExtractionPage:
    """Extractions of the reviewer's org in one status, oldest first."""
    query = select(Extraction).where(Extraction.org_id == reviewer.org_id, Extraction.status == status.value)
    if cursor:
        query = query.where(after(Extraction, cursor))
    rows = session.scalars(query.order_by(Extraction.created_at, Extraction.id).limit(limit + 1)).all()
    last = rows[limit - 1] if len(rows) > limit else None
    return ExtractionPage(
        items=[_summary(x) for x in rows[:limit]],
        next_cursor=encode_cursor(last.created_at, last.id) if last else None,
    )


@router.get("/{extraction_id}", response_model=ExtractionDetail)
def get_extraction(extraction_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> ExtractionDetail:
    try:
        return _detail(session, service.load_extraction(session, reviewer.org_id, extraction_id))
    except NotFound as exc:
        raise HTTPException(404, "extraction not found") from exc


@router.post("/{extraction_id}/approve", response_model=ReviewOut)
def approve(
    extraction_id: uuid.UUID, req: ApproveIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    """Accept the fields as they are. 422 if an issue is blocking."""
    return _review(
        session,
        lambda: service.approve(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            now=clock(),
        ),
    )


@router.post("/{extraction_id}/correct", response_model=ReviewOut)
def correct(
    extraction_id: uuid.UUID, req: CorrectIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    """Fix fields and approve. 422, and no change, if a blocking issue is left."""
    return _review(
        session,
        lambda: service.correct(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            fields=req.fields,
            doc_type=DocType(req.doc_type) if req.doc_type else None,
            now=clock(),
        ),
    )


@router.post("/{extraction_id}/reject", response_model=ReviewOut)
def reject(
    extraction_id: uuid.UUID, req: RejectIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    return _review(
        session,
        lambda: service.reject(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            reason=req.reason,
            now=clock(),
        ),
    )


@router.post("/{extraction_id}/reopen", response_model=ReviewOut)
def reopen(
    extraction_id: uuid.UUID, req: ReopenIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    """Put a `validated` extraction back into the review queue."""
    return _review(
        session,
        lambda: service.reopen(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            now=clock(),
        ),
    )


@router.get("/{extraction_id}/document", response_class=Response)
def download_document(extraction_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> Response:
    """The original file, always as an attachment and never under the sender's file name."""
    try:
        file = service.read_document(
            session, org_id=reviewer.org_id, extraction_id=extraction_id, reviewer=reviewer.actor
        )
    except NotFound as exc:
        raise HTTPException(404, "extraction not found") from exc
    except service.DocumentTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    return Response(
        content=file.content,
        media_type=file.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="document-{file.document_id}.{file.extension}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "sandbox",
        },
    )
