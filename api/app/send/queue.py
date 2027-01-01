"""The stored side of a queued send: the columns on `drafts` that hold a `SendRequest` (ADR 0035).

Every write here is a conditional UPDATE: it names the request, the draft's version and its status as
they were read. Whoever commits first wins, and the other writes nothing: a cancel, a new request, a
claim or a second worker.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import SEND_REQUEST_COLUMNS, Contact, DraftRecord, Message
from app.domain.drafts import SENDABLE
from app.domain.mailbox import stored_values
from app.domain.send_queue import SendRequest, reviewer_uuid
from app.domain.send_reasons import reason_refs
from app.services.review import Conflict, load_draft, transition_refs, utc

SYSTEM_DISPATCH = "system:dispatch"
SWEEP_LIMIT = 100  # rows cleaned up in one go; the rest follow on the next

EXPIRED, DRAFT_CHANGED, NOT_A_MEMBER, HASH_MISMATCH = (
    "expired",
    "draft_changed",
    "not_a_member",
    "hash_mismatch",
)


def stored_request(draft: DraftRecord) -> SendRequest | None:
    if draft.send_request_id is None:
        return None
    return SendRequest(
        id=draft.send_request_id,
        requested_by=draft.send_requested_by,
        requested_at=utc(draft.send_requested_at),
        body_hash=draft.send_request_hash,
        version=draft.send_request_version,
        expires_at=utc(draft.send_expires_at),
    )


def live_request(draft: DraftRecord) -> SendRequest | None:
    """The draft's request, if it is still for this draft as it is now."""
    request = stored_request(draft)
    if request is None or not request.matches(
        status=draft.status, version=draft.version, approved_hash=draft.approved_body_hash
    ):
        return None
    return request


def request_refs(request: SendRequest) -> dict[str, Any]:
    """Audit refs. The person is a typed id (or None), so the PII check can never fail the write."""
    return {"request_id": request.id, "requested_by": reviewer_uuid(request.requested_by)}


def request_values(request: SendRequest, due: datetime) -> dict[str, Any]:
    return {
        "send_not_before": due,
        "send_request_id": request.id,
        "send_requested_by": request.requested_by,
        "send_requested_at": request.requested_at,
        "send_request_hash": request.body_hash,
        "send_request_version": request.version,
        "send_expires_at": request.expires_at,
    }


def update_draft(session: Session, draft: DraftRecord, values: dict[str, Any], *where: Any) -> bool:
    """Write queue columns if the draft still has the version and status it was read with. The
    version is not bumped: a queue entry changes nothing about the draft. Does not commit."""
    result = session.execute(
        update(DraftRecord)
        .where(
            DraftRecord.id == draft.id,
            DraftRecord.org_id == draft.org_id,
            DraftRecord.version == draft.version,
            DraftRecord.status == draft.status,
            *where,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def clear_request(
    session: Session, draft: DraftRecord, request_id: uuid.UUID | None = None, *where: Any
) -> bool:
    """Take the draft out of the queue. `request_id` limits it to that request. Does not commit."""
    this = DraftRecord.send_request_id
    which = this.is_not(None) if request_id is None else this == request_id
    nothing = {"send_not_before": None, **dict.fromkeys(SEND_REQUEST_COLUMNS)}
    return update_draft(session, draft, nothing, which, *where)


def cancel(
    session: Session,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    request_id: uuid.UUID,
    reviewer: str,
) -> DraftRecord:
    """A reviewer takes back a queued send. The draft stays approved. Commits.

    Raises Conflict if that request is not queued any more: it was sent, is being sent, or was
    replaced. If a worker claims the draft first, this changes no row."""
    draft = load_draft(session, org_id, draft_id)
    request = live_request(draft)
    if request is None or request.id != request_id or not clear_request(session, draft, request_id):
        session.rollback()
        raise Conflict("this reply is not queued any more: it is being sent, was sent or was changed")
    record(
        session,
        actor=reviewer,
        action="send.cancelled",
        entity=f"draft:{draft.id}",
        refs={
            **transition_refs(draft, draft.status, draft.status, draft.version),
            **request_refs(request),
        },
    )
    session.commit()
    return load_draft(session, org_id, draft_id)


def void(session: Session, draft: DraftRecord, request: SendRequest, reason: str) -> bool:
    """End a request that must not leave, and say why. Commits. False: someone else was first."""
    if not clear_request(session, draft, request.id):
        session.rollback()
        return False
    record(
        session,
        actor=SYSTEM_DISPATCH,
        action="send.expired" if reason == EXPIRED else "send.request_void",
        entity=f"draft:{draft.id}",
        refs={
            **transition_refs(draft, draft.status, draft.status, draft.version),
            **request_refs(request),
            **reason_refs(reason),
        },
    )
    session.commit()
    return True


def sweep(session: Session, org_id: str, now: datetime) -> int:
    """Clear the requests that can never leave: expired ones, and those left on a draft that is not
    the one they were made for (code from before the queue claims a draft without clearing them)."""
    rows = session.scalars(
        select(DraftRecord)
        .where(
            DraftRecord.org_id == org_id,
            DraftRecord.send_request_id.is_not(None),
            or_(
                DraftRecord.send_expires_at <= now,
                DraftRecord.status.not_in(SENDABLE),
                DraftRecord.version != DraftRecord.send_request_version,
                DraftRecord.approved_body_hash.is_distinct_from(DraftRecord.send_request_hash),
            ),
        )
        .limit(SWEEP_LIMIT)
    ).all()
    cleared = 0
    for draft in rows:
        reason = EXPIRED if live_request(draft) else DRAFT_CHANGED
        cleared += void(session, draft, stored_request(draft), reason)
    session.commit()
    return cleared


def due_requests(
    session: Session, org_id: str, now: datetime, mailbox: str | None = None
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(draft id, request id) of what may leave now, the longest due first. With `mailbox`, only
    replies to mail that it received: the others wait for theirs, or expire. Replies to a paused
    contact are left where they are (ADR 0039); the org's pause is the dispatcher's to check."""
    paused = exists().where(
        Contact.org_id == org_id, Contact.email == func.lower(func.trim(Message.sender)), Contact.paused
    )
    query = (
        select(DraftRecord.id, DraftRecord.send_request_id)
        .join(Message, Message.id == DraftRecord.message_id)
        .where(
            DraftRecord.org_id == org_id,
            Message.org_id == org_id,
            Message.source == "email",
            DraftRecord.send_request_id.is_not(None),
            DraftRecord.send_not_before <= now,
            DraftRecord.send_expires_at > now,
            DraftRecord.status.in_(SENDABLE),
            DraftRecord.version == DraftRecord.send_request_version,
            DraftRecord.approved_body_hash == DraftRecord.send_request_hash,
            ~paused,
        )
        .order_by(DraftRecord.send_not_before, DraftRecord.send_requested_at, DraftRecord.id)
    )
    if mailbox is not None:
        query = query.where(Message.provider.in_(stored_values(mailbox)))
    return [(draft_id, request_id) for draft_id, request_id in session.execute(query)]
