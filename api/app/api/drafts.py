"""Review API (task 1.5): list and read drafts, approve, edit-and-approve, reject, send, reconcile.

Every endpoint needs the dev reviewer identity (see `deps.get_reviewer`) and is scoped to its org:
another org's draft is 404. Approval never sends; only POST /drafts/{id}/send does.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select

from app.api.deps import ClockDep, ProviderDep, ReviewerDep, SessionDep, SettingsDep
from app.db.models import DraftRecord, Message
from app.domain.drafts import MAX_REJECTION_REASON, DraftStatus
from app.domain.guardrail import MAX_BODY_CHARS
from app.send import service as send_service
from app.services import review
from app.services.review import utc

router = APIRouter(prefix="/drafts", tags=["drafts"])

MAX_PAGE = 100


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApproveIn(_In):
    expected_version: int = Field(ge=1)
    acknowledged_flags: list[str] = Field(default_factory=list, max_length=20)


class EditIn(_In):
    expected_version: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=MAX_BODY_CHARS)
    acknowledged_flags: list[str] = Field(default_factory=list, max_length=20)


class RejectIn(_In):
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=MAX_REJECTION_REASON)


class SendIn(_In):
    # Deliberately no recipient, subject or body: they come from the stored message and draft.
    expected_version: int = Field(ge=1)


class ResolveIn(_In):
    expected_version: int = Field(ge=1)
    outcome: Literal["sent", "not_sent"]


class MessageOut(BaseModel):
    id: uuid.UUID
    sender: str
    subject: str
    body: str
    received_at: datetime
    thread_id: str


class DraftSummary(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    status: str
    version: int
    category: str
    urgency: str
    subject: str
    guardrail_flags: list[str]
    created_at: datetime


class DraftDetail(BaseModel):
    id: uuid.UUID
    status: str
    version: int
    body: str
    original_body: str
    category: str
    category_confidence: float
    urgency: str
    model: str
    guardrail_flags: list[str]
    guardrail_reasons: list[str]
    auto_send_allowed: bool
    cited_passages: list[dict[str, Any]]
    flag_acks: list[dict[str, Any]]
    reviewed_by: str | None
    approved_by: str | None
    approved_at: datetime | None
    rejection_reason: str | None
    send_attempts: int
    send_claimed_at: datetime | None
    send_not_before: datetime | None
    sent_at: datetime | None
    provider_message_id: str | None
    send_error: str | None
    created_at: datetime
    message: MessageOut


class DraftPage(BaseModel):
    items: list[DraftSummary]
    next_cursor: str | None


class ReviewOut(BaseModel):
    changed: bool
    draft: DraftDetail


class SendOut(BaseModel):
    outcome: str
    reason: str | None = None
    retry_at: datetime | None = None
    draft: DraftDetail


def _detail(draft: DraftRecord, message: Message) -> DraftDetail:
    return DraftDetail(
        id=draft.id,
        status=draft.status,
        version=draft.version,
        body=draft.body,
        original_body=draft.original_body,
        category=draft.category,
        category_confidence=draft.category_confidence,
        urgency=draft.urgency,
        model=draft.model,
        guardrail_flags=list(draft.guardrail_flags),
        guardrail_reasons=list(draft.guardrail_reasons),
        auto_send_allowed=draft.auto_send_allowed,
        cited_passages=[
            {"id": c.get("id"), "source": c.get("source"), "text": c.get("text")} for c in draft.citations
        ],
        flag_acks=list(draft.flag_acks),
        reviewed_by=draft.reviewed_by,
        approved_by=draft.approved_by,
        approved_at=utc(draft.approved_at),
        rejection_reason=draft.rejection_reason,
        send_attempts=draft.send_attempts,
        send_claimed_at=utc(draft.send_claimed_at),
        send_not_before=utc(draft.send_not_before),
        sent_at=utc(draft.sent_at),
        provider_message_id=draft.provider_message_id,
        send_error=draft.send_error,
        created_at=utc(draft.created_at),
        message=MessageOut(
            id=message.id,
            sender=message.sender,
            subject=message.subject,
            body=message.body,
            received_at=utc(message.received_at),
            thread_id=message.thread_id,
        ),
    )


def _detail_for(session, draft: DraftRecord) -> DraftDetail:
    return _detail(draft, review.load_message(session, draft))


def _encode_cursor(created_at: datetime, draft_id: uuid.UUID) -> str:
    raw = f"{utc(created_at).isoformat()}|{draft_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        created, did = base64.urlsafe_b64decode(cursor.encode("ascii")).decode().split("|")
        return utc(datetime.fromisoformat(created)), uuid.UUID(did)
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise HTTPException(422, "invalid cursor") from exc


def _errors(fn):
    """Map service errors to HTTP status codes."""
    try:
        return fn()
    except review.NotFound as exc:
        raise HTTPException(404, "draft not found") from exc
    except review.AcknowledgementRequired as exc:
        raise HTTPException(
            422,
            {
                "error": "acknowledgement_required",
                "missing": exc.missing,
                "flags": exc.flags,
                "new_flags": exc.new_flags,
                "reasons": exc.reasons,
            },
        ) from exc
    except review.InvalidInput as exc:
        raise HTTPException(422, str(exc)) from exc
    except review.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("", response_model=DraftPage)
def list_drafts(
    session: SessionDep,
    reviewer: ReviewerDep,
    status: DraftStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    cursor: str | None = None,
) -> DraftPage:
    """Drafts of the reviewer's org, oldest first, keyset-paginated on (created_at, id)."""
    query = (
        select(DraftRecord, Message.subject)
        .join(Message, and_(Message.id == DraftRecord.message_id, Message.org_id == DraftRecord.org_id))
        .where(DraftRecord.org_id == reviewer.org_id)
    )
    if status is not None:
        query = query.where(DraftRecord.status == status.value)
    if cursor:
        created, did = _decode_cursor(cursor)
        query = query.where(
            or_(
                DraftRecord.created_at > created,
                and_(DraftRecord.created_at == created, DraftRecord.id > did),
            )
        )
    rows = session.execute(query.order_by(DraftRecord.created_at, DraftRecord.id).limit(limit + 1)).all()
    items = [
        DraftSummary(
            id=d.id,
            message_id=d.message_id,
            status=d.status,
            version=d.version,
            category=d.category,
            urgency=d.urgency,
            subject=subject,
            guardrail_flags=list(d.guardrail_flags),
            created_at=utc(d.created_at),
        )
        for d, subject in rows[:limit]
    ]
    next_cursor = (
        _encode_cursor(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    )
    return DraftPage(items=items, next_cursor=next_cursor)


@router.get("/{draft_id}", response_model=DraftDetail)
def get_draft(draft_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> DraftDetail:
    return _errors(lambda: _detail_for(session, review.load_draft(session, reviewer.org_id, draft_id)))


@router.post("/{draft_id}/approve", response_model=ReviewOut)
def approve(
    draft_id: uuid.UUID, req: ApproveIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    def run() -> ReviewOut:
        result = review.approve(
            session,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            acknowledged_flags=req.acknowledged_flags,
            now=clock(),
        )
        return ReviewOut(changed=result.changed, draft=_detail_for(session, result.draft))

    return _errors(run)


@router.post("/{draft_id}/edit", response_model=ReviewOut)
def edit(
    draft_id: uuid.UUID, req: EditIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    def run() -> ReviewOut:
        result = review.edit_and_approve(
            session,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            body=req.body,
            acknowledged_flags=req.acknowledged_flags,
            now=clock(),
        )
        return ReviewOut(changed=result.changed, draft=_detail_for(session, result.draft))

    return _errors(run)


@router.post("/{draft_id}/reject", response_model=ReviewOut)
def reject(
    draft_id: uuid.UUID, req: RejectIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ReviewOut:
    def run() -> ReviewOut:
        result = review.reject(
            session,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            reason=req.reason,
            now=clock(),
        )
        return ReviewOut(changed=result.changed, draft=_detail_for(session, result.draft))

    return _errors(run)


_SEND_STATUS = {
    send_service.SENT: 200,
    send_service.ALREADY_SENT: 200,
    send_service.DEFERRED: 202,
    send_service.BLOCKED: 409,
    send_service.FAILED: 502,
    send_service.UNKNOWN: 502,
}


def _send_response(session, result: send_service.SendResult) -> JSONResponse:
    out = SendOut(
        outcome=result.outcome,
        reason=result.reason,
        retry_at=utc(result.retry_at),
        draft=_detail_for(session, result.draft),
    )
    return JSONResponse(out.model_dump(mode="json"), status_code=_SEND_STATUS.get(result.outcome, 200))


def _lease(settings) -> timedelta:
    return timedelta(seconds=settings.send_lease_s)


@router.post("/{draft_id}/send", response_model=SendOut)
def send(
    draft_id: uuid.UUID,
    req: SendIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    provider: ProviderDep,
    clock: ClockDep,
) -> JSONResponse:
    """The only way to send. 200 sent, 202 deferred (quiet hours / frequency), 409 blocked or a
    conflict, 502 when the provider refused (send_failed) or the outcome is unknown."""

    def run() -> JSONResponse:
        result = send_service.send_draft(
            session,
            provider,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            now=clock(),
        )
        return _send_response(session, result)

    return _errors(run)


@router.post("/{draft_id}/reconcile", response_model=SendOut)
def reconcile(
    draft_id: uuid.UUID,
    session: SessionDep,
    reviewer: ReviewerDep,
    provider: ProviderDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> JSONResponse:
    """Look the message up by its Message-ID; never sends."""

    def run() -> JSONResponse:
        result = send_service.reconcile(
            session,
            provider,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            actor=reviewer.actor,
            now=clock(),
            lease=_lease(settings),
        )
        return JSONResponse(
            SendOut(
                outcome=result.outcome, reason=result.reason, draft=_detail_for(session, result.draft)
            ).model_dump(mode="json")
        )

    return _errors(run)


@router.post("/{draft_id}/resolve-send", response_model=SendOut)
def resolve_send(
    draft_id: uuid.UUID,
    req: ResolveIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    provider: ProviderDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> JSONResponse:
    def run() -> JSONResponse:
        result = send_service.resolve_send(
            session,
            provider,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            reviewer=reviewer.actor,
            expected_version=req.expected_version,
            outcome=req.outcome,
            now=clock(),
            lease=_lease(settings),
        )
        return JSONResponse(
            SendOut(
                outcome=result.outcome, reason=result.reason, draft=_detail_for(session, result.draft)
            ).model_dump(mode="json")
        )

    return _errors(run)
