"""Extraction review API (task 1.6a): list, read, approve, correct, reject, reopen, and download
the document. And an owner sends a failed webhook delivery again (ADR 0042).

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

from app.api.deps import ClockDep, Reviewer, ReviewerDep, SessionDep, SettingsDep, TokenFirstRoute
from app.api.paging import MAX_PAGE, after, encode_cursor
from app.config import Settings
from app.db.models import Extraction, MessageAttachment
from app.domain.drafts import MAX_REJECTION_REASON
from app.domain.extraction import DocType, ExtractionStatus, Issue
from app.domain.fields import MAX_VALUE_CHARS
from app.services import extraction_push as push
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


class SendAgainIn(_In):
    """`expected_version` is the delivery's, not the extraction's."""

    delivery_id: uuid.UUID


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


class DeliveryOut(BaseModel):
    """The newest version that was queued for the customer's webhook."""

    id: uuid.UUID
    version: int  # for sending it again
    extraction_version: int
    state: str
    attempts: int  # since it was queued or sent again
    last_attempt_at: datetime | None
    next_attempt_at: datetime | None
    http_status: int | None
    error_code: str | None
    host: str | None  # never more of the address; null: no webhook is set up now
    may_send_again: bool


class ExtractionDetail(ExtractionSummary):
    fields: list[FieldOut]
    original_fields: list[FieldOut]
    ocr_engine: str
    reviewed_by: str | None
    reviewed_at: datetime | None
    rejection_reason: str | None
    sources: list[SourceOut]
    delivery: DeliveryOut | None  # null: nothing was queued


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


def _delivery(session: Session, x: Extraction, reviewer: Reviewer, settings: Settings) -> DeliveryOut | None:
    delivery = push.latest(session, x.org_id, x.id)
    if delivery is None:
        return None
    last, following = push.seen_at(delivery)
    here = settings.pushes(x.org_id)
    return DeliveryOut(
        id=delivery.id,
        version=delivery.version,
        extraction_version=delivery.extraction_version,
        state=delivery.state,
        attempts=delivery.attempts,
        last_attempt_at=last,
        next_attempt_at=following,
        http_status=delivery.http_status,
        error_code=delivery.error_code,
        host=settings.extraction_webhook.host if here else None,
        may_send_again=here and reviewer.role == "owner" and push.can_send_again(delivery, x),
    )


def _detail(session: Session, x: Extraction, delivery: DeliveryOut | None = None) -> ExtractionDetail:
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
        delivery=delivery,
    )


def _review(
    session: Session,
    reviewer: Reviewer,
    settings: Settings,
    call: Callable[[], service.ExtractionReviewResult],
) -> ReviewOut:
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
    delivery = _delivery(session, result.extraction, reviewer, settings)
    return ReviewOut(changed=result.changed, extraction=_detail(session, result.extraction, delivery))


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
def get_extraction(
    extraction_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep, settings: SettingsDep
) -> ExtractionDetail:
    try:
        extraction = service.load_extraction(session, reviewer.org_id, extraction_id)
        return _detail(session, extraction, _delivery(session, extraction, reviewer, settings))
    except NotFound as exc:
        raise HTTPException(404, "extraction not found") from exc


@router.post("/{extraction_id}/approve", response_model=ReviewOut)
def approve(
    extraction_id: uuid.UUID,
    req: ApproveIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> ReviewOut:
    """Accept the fields as they are. 422 if an issue is blocking."""
    return _review(
        session,
        reviewer,
        settings,
        lambda: service.approve(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            now=clock(),
            push=settings.pushes(reviewer.org_id),
        ),
    )


@router.post("/{extraction_id}/correct", response_model=ReviewOut)
def correct(
    extraction_id: uuid.UUID,
    req: CorrectIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> ReviewOut:
    """Fix fields and approve. 422, and no change, if a blocking issue is left."""
    return _review(
        session,
        reviewer,
        settings,
        lambda: service.correct(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            fields=req.fields,
            doc_type=DocType(req.doc_type) if req.doc_type else None,
            now=clock(),
            push=settings.pushes(reviewer.org_id),
        ),
    )


@router.post("/{extraction_id}/reject", response_model=ReviewOut)
def reject(
    extraction_id: uuid.UUID,
    req: RejectIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> ReviewOut:
    return _review(
        session,
        reviewer,
        settings,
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
    extraction_id: uuid.UUID,
    req: ReopenIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> ReviewOut:
    """Put a `validated` extraction back into the review queue."""
    return _review(
        session,
        reviewer,
        settings,
        lambda: service.reopen(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            now=clock(),
        ),
    )


@router.post("/{extraction_id}/delivery/retry", response_model=ExtractionDetail)
def send_delivery_again(
    extraction_id: uuid.UUID,
    req: SendAgainIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> ExtractionDetail:
    """Queue a failed delivery again. 403 not an owner, 409 it is not failed any more, the extraction
    changed, or no webhook is set up."""
    if reviewer.role != "owner":
        raise HTTPException(403, "only an owner may send a delivery again")
    try:
        if not settings.pushes(reviewer.org_id):
            service.load_extraction(session, reviewer.org_id, extraction_id)
            raise Conflict("no webhook is set up")
        push.send_again(
            session,
            org_id=reviewer.org_id,
            extraction_id=extraction_id,
            delivery_id=req.delivery_id,
            expected_version=req.expected_version,
            actor=reviewer.actor,
            now=clock(),
        )
        extraction = service.load_extraction(session, reviewer.org_id, extraction_id)
    except NotFound as exc:
        raise HTTPException(404, "extraction not found") from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return _detail(session, extraction, _delivery(session, extraction, reviewer, settings))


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
