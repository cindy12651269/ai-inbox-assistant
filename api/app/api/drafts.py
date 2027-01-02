"""Review API (task 1.5): list and read drafts, approve, edit-and-approve, reject, send, reconcile.

Every endpoint needs the signed-in reviewer (see `deps.get_reviewer`) and is scoped to its org:
another org's draft is 404. Approval never sends; only POST /drafts/{id}/send does, at once or, in
quiet hours or at the frequency limit, by queueing the request for the worker (ADR 0035).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, select

from app.api.deps import (
    ClockDep,
    ProviderDep,
    Reviewer,
    ReviewerDep,
    SessionDep,
    SettingsDep,
    TokenFirstRoute,
)
from app.api.paging import MAX_PAGE, after, encode_cursor
from app.config import Settings
from app.db.models import DraftRecord, Message
from app.domain.crm import SyncState
from app.domain.drafts import MAX_REJECTION_REASON, SENDABLE, DraftStatus
from app.domain.guardrail import MAX_BODY_CHARS
from app.domain.memory import MAX_TEXT as MAX_MEMORY_TEXT
from app.domain.send_queue import queue_state, worker_running
from app.domain.sending import reply_subject
from app.send import queue as send_queue
from app.send import service as send_service
from app.services import crm_sync, review
from app.services.review import utc
from app.services.send_worker import last_seen

router = APIRouter(prefix="/drafts", tags=["drafts"], route_class=TokenFirstRoute)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# What a client says about itself, for the audit row only. Nothing is decided by it.
Via = Literal["mcp", "extension"]


class ApproveIn(_In):
    expected_version: int = Field(ge=1)
    acknowledged_flags: list[str] = Field(default_factory=list, max_length=20)
    via: Via | None = None


class EditIn(_In):
    expected_version: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=MAX_BODY_CHARS)
    acknowledged_flags: list[str] = Field(default_factory=list, max_length=20)
    # Optional, and never filled in for the reviewer: a note to keep about this contact (ADR 0020).
    remember: str | None = Field(default=None, min_length=1, max_length=MAX_MEMORY_TEXT)
    via: Via | None = None


class RejectIn(_In):
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=MAX_REJECTION_REASON)


class SendIn(_In):
    # Deliberately no recipient, subject or body: they come from the stored message and draft.
    expected_version: int = Field(ge=1)


class CrmRetryIn(_In):
    expected_version: int = Field(ge=1)  # the sync's, not the draft's


class CancelSendIn(_In):
    request_id: uuid.UUID  # what the reviewer saw: a newer request is not cancelled by mistake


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
    source: str  # "email", or "form": such a message can never be answered from here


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


class QueuedSend(BaseModel):
    """A send that waits for the worker. The API cannot tell whether one is running."""

    request_id: uuid.UUID
    requested_at: datetime
    due_at: datetime
    expires_at: datetime
    state: Literal["queued", "overdue", "expired"]


class SendWorkerOut(BaseModel):
    running: bool
    seen_at: datetime | None  # None: none was ever seen


class CrmOut(BaseModel):
    """What the CRM was told of this approval. Nothing of what it holds."""

    version: int  # for trying again; the sync's, not the draft's
    state: str
    attempts: int  # since it was queued or tried again
    last_attempt_at: datetime | None
    next_attempt_at: datetime | None
    http_status: int | None
    error_code: str | None
    set_up: bool  # false: no CRM is set up now
    may_try_again: bool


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
    queued_send: QueuedSend | None
    # Why this draft could not leave now even if a reviewer pressed Send: a pause, an opt-out or no
    # consent. None if nothing of that is in the way, or if the draft is not one to send.
    send_hold: str | None
    # Whether a worker that would send a queued reply is running; None if the draft is not one to send.
    send_worker: SendWorkerOut | None
    sent_at: datetime | None
    provider_message_id: str | None
    send_error: str | None
    created_at: datetime
    reply_subject: str  # the subject a send would use, for the confirmation
    message: MessageOut
    crm: CrmOut | None  # null: nothing was queued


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


def _queued(draft: DraftRecord, now: datetime | None) -> QueuedSend | None:
    request = send_queue.live_request(draft)
    if request is None or now is None:
        return None
    due = utc(draft.send_not_before)
    return QueuedSend(
        request_id=request.id,
        requested_at=request.requested_at,
        due_at=due,
        expires_at=request.expires_at,
        state=queue_state(due, request.expires_at, now),
    )


def _detail(
    draft: DraftRecord,
    message: Message,
    now: datetime | None = None,
    send_hold: str | None = None,
    send_worker: SendWorkerOut | None = None,
    crm: CrmOut | None = None,
) -> DraftDetail:
    """`now` is for the state of a queued send. The demo gives none of the four: it
    sends, queues and syncs nothing."""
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
        queued_send=_queued(draft, now),
        send_hold=send_hold,
        send_worker=send_worker,
        sent_at=utc(draft.sent_at),
        provider_message_id=draft.provider_message_id,
        send_error=draft.send_error,
        created_at=utc(draft.created_at),
        reply_subject=reply_subject(message.subject),
        message=MessageOut(
            id=message.id,
            sender=message.sender,
            subject=message.subject,
            body=message.body,
            received_at=utc(message.received_at),
            thread_id=message.thread_id,
            source=message.source,
        ),
        crm=crm,
    )


def _crm(session, draft: DraftRecord, reviewer: Reviewer, settings: Settings) -> CrmOut | None:
    row = crm_sync.of_draft(session, draft.org_id, draft.id)
    if row is None:
        return None
    last, following = crm_sync.seen_at(row)
    set_up = settings.syncs_crm(draft.org_id)
    return CrmOut(
        version=row.version,
        state=row.state,
        attempts=row.attempts,
        last_attempt_at=last,
        next_attempt_at=following,
        http_status=row.http_status,
        error_code=row.error_code,
        set_up=set_up,
        may_try_again=set_up and reviewer.role == "owner" and row.state == SyncState.FAILED,
    )


def _detail_for(
    session, draft: DraftRecord, now: datetime, reviewer: Reviewer, settings: Settings
) -> DraftDetail:
    message, hold, worker = review.load_message(session, draft), None, None
    if DraftStatus(draft.status) in SENDABLE and message.source == "email":
        permission = send_service.permission_now(
            session, draft.org_id, message.sender, send_service.SEND_CHANNEL
        )
        hold = None if permission.allowed else permission.reason
        seen_at = last_seen(session, draft.org_id)
        worker = SendWorkerOut(running=worker_running(seen_at, now), seen_at=seen_at)
    return _detail(draft, message, now, hold, worker, _crm(session, draft, reviewer, settings))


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
        query = query.where(after(DraftRecord, cursor))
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
        encode_cursor(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    )
    return DraftPage(items=items, next_cursor=next_cursor)


@router.get("/{draft_id}", response_model=DraftDetail)
def get_draft(
    draft_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep, settings: SettingsDep
) -> DraftDetail:
    return _errors(
        lambda: _detail_for(
            session, review.load_draft(session, reviewer.org_id, draft_id), clock(), reviewer, settings
        )
    )


@router.post("/{draft_id}/approve", response_model=ReviewOut)
def approve(
    draft_id: uuid.UUID,
    req: ApproveIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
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
            via=req.via,
            sync_crm=settings.syncs_crm(reviewer.org_id),
        )
        return ReviewOut(
            changed=result.changed, draft=_detail_for(session, result.draft, clock(), reviewer, settings)
        )

    return _errors(run)


@router.post("/{draft_id}/edit", response_model=ReviewOut)
def edit(
    draft_id: uuid.UUID,
    req: EditIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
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
            remember=req.remember,
            via=req.via,
            sync_crm=settings.syncs_crm(reviewer.org_id),
        )
        return ReviewOut(
            changed=result.changed, draft=_detail_for(session, result.draft, clock(), reviewer, settings)
        )

    return _errors(run)


@router.post("/{draft_id}/reject", response_model=ReviewOut)
def reject(
    draft_id: uuid.UUID,
    req: RejectIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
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
        return ReviewOut(
            changed=result.changed, draft=_detail_for(session, result.draft, clock(), reviewer, settings)
        )

    return _errors(run)


@router.post("/{draft_id}/crm/retry", response_model=DraftDetail)
def try_crm_again(
    draft_id: uuid.UUID,
    req: CrmRetryIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> DraftDetail:
    """Queue a failed CRM sync again; it sends nothing to the contact. 403 not an owner, 409 it is not
    failed any more or no CRM is set up."""
    if reviewer.role != "owner":
        raise HTTPException(403, "only an owner may try the CRM sync again")

    def run() -> DraftDetail:
        review.load_draft(session, reviewer.org_id, draft_id)
        if not settings.syncs_crm(reviewer.org_id):
            raise review.Conflict("no CRM is set up")
        crm_sync.try_again(
            session,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            expected_version=req.expected_version,
            actor=reviewer.actor,
            now=clock(),
        )
        draft = review.load_draft(session, reviewer.org_id, draft_id)
        return _detail_for(session, draft, clock(), reviewer, settings)

    return _errors(run)


_SEND_STATUS = {
    send_service.SENT: 200,
    send_service.ALREADY_SENT: 200,
    send_service.QUEUED: 202,
    send_service.BLOCKED: 409,
    send_service.PAUSED: 409,
    send_service.FAILED: 502,
    send_service.UNKNOWN: 502,
}


def _send_response(
    session, result: send_service.SendResult, clock, reviewer: Reviewer, settings: Settings
) -> JSONResponse:
    out = SendOut(
        outcome=result.outcome,
        reason=result.reason,
        retry_at=utc(result.retry_at),
        draft=_detail_for(session, result.draft, clock(), reviewer, settings),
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
    settings: SettingsDep,
) -> JSONResponse:
    """The only way to send. 200 sent, 202 queued (quiet hours / frequency), 409 blocked, paused or a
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
            deadline_s=settings.send_deadline_s,
        )
        return _send_response(session, result, clock, reviewer, settings)

    return _errors(run)


@router.post("/{draft_id}/cancel-send", response_model=SendOut)
def cancel_send(
    draft_id: uuid.UUID,
    req: CancelSendIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> SendOut:
    """Take back a queued send. 409 if it is not queued any more (being sent, sent or changed)."""

    def run() -> SendOut:
        draft = send_queue.cancel(
            session,
            org_id=reviewer.org_id,
            draft_id=draft_id,
            request_id=req.request_id,
            reviewer=reviewer.actor,
        )
        return SendOut(outcome="cancelled", draft=_detail_for(session, draft, clock(), reviewer, settings))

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
                outcome=result.outcome,
                reason=result.reason,
                draft=_detail_for(session, result.draft, clock(), reviewer, settings),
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
                outcome=result.outcome,
                reason=result.reason,
                draft=_detail_for(session, result.draft, clock(), reviewer, settings),
            ).model_dump(mode="json")
        )

    return _errors(run)
