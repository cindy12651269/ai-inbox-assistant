"""The inbox (task 2.1): list and read the org's messages. Read only; not mounted in the public
demo.

Same signed-in reviewer and org scoping as the drafts API: another org's message is 404.
"""

from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, exists, or_, select

from app.api.deps import ReviewerDep, SessionDep
from app.api.paging import MAX_PAGE, before, encode_cursor
from app.db.models import DraftRecord, Extraction, Message, MessageAttachment
from app.services.review import utc

router = APIRouter(prefix="/messages", tags=["messages"])

MAX_SEARCH = 100


class DraftRef(BaseModel):
    id: uuid.UUID
    status: str
    urgency: str
    guardrail_flags: list[str]


class MessageSummary(BaseModel):
    id: uuid.UUID
    sender: str
    subject: str
    received_at: datetime
    triage_status: str
    draft: DraftRef | None
    has_attachments: bool


class MessagePage(BaseModel):
    items: list[MessageSummary]
    next_cursor: str | None


class AttachmentOut(BaseModel):
    filename: str
    extraction_id: uuid.UUID | None  # None: nothing was extracted from this file


class MessageDetail(BaseModel):
    id: uuid.UUID
    sender: str
    subject: str
    body: str
    received_at: datetime
    triage_status: str
    draft_id: uuid.UUID | None
    attachments: list[AttachmentOut]


def _draft_of_message():
    return and_(DraftRecord.message_id == Message.id, DraftRecord.org_id == Message.org_id)


def _search_text(q: str) -> str:
    q = q.strip()
    if not q or any(unicodedata.category(c) in ("Cc", "Cs") for c in q):
        raise HTTPException(422, "the search text is empty or holds control characters")
    return q


@router.get("", response_model=MessagePage)
def list_messages(
    session: SessionDep,
    reviewer: ReviewerDep,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    cursor: str | None = None,
    q: Annotated[str | None, Query(max_length=MAX_SEARCH)] = None,
) -> MessagePage:
    """Newest first, keyset-paginated on (received_at, id). No message bodies. `q` keeps the messages
    whose sender or subject contains it, in any case; `%` and `_` in it mean themselves."""
    attached = exists().where(
        MessageAttachment.message_id == Message.id, MessageAttachment.org_id == Message.org_id
    )
    query = (
        select(
            Message.id,
            Message.sender,
            Message.subject,
            Message.received_at,
            Message.triage_status,
            attached.label("has_attachments"),
            DraftRecord.id.label("draft_id"),
            DraftRecord.status,
            DraftRecord.urgency,
            DraftRecord.guardrail_flags,
        )
        .outerjoin(DraftRecord, _draft_of_message())
        .where(Message.org_id == reviewer.org_id)
    )
    if q is not None:
        text = _search_text(q)
        query = query.where(
            or_(
                Message.sender.icontains(text, autoescape=True),
                Message.subject.icontains(text, autoescape=True),
            )
        )
    if cursor:
        query = query.where(before(Message.received_at, Message.id, cursor))
    rows = session.execute(
        query.order_by(Message.received_at.desc(), Message.id.desc()).limit(limit + 1)
    ).all()
    items = [
        MessageSummary(
            id=row.id,
            sender=row.sender,
            subject=row.subject,
            received_at=utc(row.received_at),
            triage_status=row.triage_status,
            draft=DraftRef(
                id=row.draft_id,
                status=row.status,
                urgency=row.urgency,
                guardrail_flags=list(row.guardrail_flags),
            )
            if row.draft_id
            else None,
            has_attachments=row.has_attachments,
        )
        for row in rows[:limit]
    ]
    last = rows[limit - 1] if len(rows) > limit else None
    return MessagePage(items=items, next_cursor=encode_cursor(last.received_at, last.id) if last else None)


@router.get("/{message_id}", response_model=MessageDetail)
def get_message(message_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> MessageDetail:
    row = session.execute(
        select(Message, DraftRecord.id)
        .outerjoin(DraftRecord, _draft_of_message())
        .where(Message.id == message_id, Message.org_id == reviewer.org_id)
    ).first()
    if row is None:
        raise HTTPException(404, "message not found")
    message, draft_id = row
    attachments = session.execute(
        select(MessageAttachment.filename, Extraction.id)
        .outerjoin(
            Extraction,
            and_(
                Extraction.document_id == MessageAttachment.document_id,
                Extraction.org_id == MessageAttachment.org_id,
            ),
        )
        .where(MessageAttachment.message_id == message.id, MessageAttachment.org_id == reviewer.org_id)
        .order_by(MessageAttachment.created_at, MessageAttachment.id)
    )
    return MessageDetail(
        id=message.id,
        sender=message.sender,
        subject=message.subject,
        body=message.body,
        received_at=utc(message.received_at),
        triage_status=message.triage_status,
        draft_id=draft_id,
        attachments=[AttachmentOut(filename=f, extraction_id=x) for f, x in attachments],
    )
