"""Human review of drafts: approve, edit-and-approve, reject (task 1.5, ADR 0007).

Every change goes through `domain.drafts.transition`, then is written with an optimistic lock:

    UPDATE drafts SET ..., version = version + 1
    WHERE id = :id AND org_id = :org AND version = :expected AND status = :from

Of two reviewers acting on one draft, the database lets exactly one change the row. The other
sees zero rows updated and gets a conflict, unless it asked for exactly what already happened
(a repeated approve, or the same edit): that is a no-op and succeeds.

Every query filters by `org_id`: a draft of another org is "not found". Each function commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import SEND_REQUEST_COLUMNS, DraftRecord, Message
from app.domain.drafts import (
    Action,
    Draft,
    DraftStatus,
    InvalidTransition,
    body_hash,
    missing_acks,
    transition,
)
from app.domain.guardrail import MAX_BODY_CHARS, Flag, check_draft
from app.domain.memory import MemoryRefused, MemorySource
from app.domain.triage import Category
from app.services import memory as memory_service
from app.services.crm_queue import queue_sync


class NotFound(LookupError):
    """No such draft in this org (a draft of another org is not found either)."""


class Conflict(Exception):
    """The draft changed meanwhile, or the action is not allowed in its current state."""


class AcknowledgementRequired(Exception):
    """Guardrail flags must be acknowledged before approval. Nothing was changed."""

    def __init__(self, flags: list[str], missing: list[str], reasons: list[str], new_flags: list[str]):
        super().__init__(f"acknowledge guardrail flags first: {', '.join(missing)}")
        self.flags, self.missing, self.reasons, self.new_flags = flags, missing, reasons, new_flags


class InvalidInput(ValueError):
    """The request itself is invalid (e.g. an empty edit). Nothing was changed."""


@dataclass(frozen=True)
class ReviewResult:
    draft: DraftRecord
    changed: bool  # False for an idempotent repeat


def utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; every stored time is UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def load_draft(session: Session, org_id: str, draft_id: uuid.UUID) -> DraftRecord:
    draft = session.scalar(
        select(DraftRecord)
        .where(DraftRecord.id == draft_id, DraftRecord.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    if draft is None:
        raise NotFound("draft not found")
    return draft


def load_message(session: Session, draft: DraftRecord) -> Message:
    message = session.scalar(
        select(Message).where(Message.id == draft.message_id, Message.org_id == draft.org_id)
    )
    if message is None:  # an org mismatch between a draft and its message is corruption
        raise NotFound("message not found")
    return message


def to_domain(draft: DraftRecord) -> Draft:
    return Draft(
        id=str(draft.id),
        message_id=str(draft.message_id),
        body=draft.body,
        status=DraftStatus(draft.status),
        reviewed_by=draft.reviewed_by,
        approved_body_hash=draft.approved_body_hash,
        rejection_reason=draft.rejection_reason,
    )


def apply(
    session: Session,
    draft: DraftRecord,
    action: Action,
    actor: str,
    *,
    expected_version: int,
    now: datetime,
    new_body: str | None = None,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
    extra_where: Iterable[Any] = (),
) -> Draft | None:
    """Run `action` through the domain, then write it with the optimistic lock.

    Returns the new domain draft, or None if the row changed meanwhile (zero rows updated).
    Raises InvalidTransition if the domain refuses. Does not commit.
    """
    updated, _event = transition(to_domain(draft), action, actor, new_body=new_body, reason=reason, now=now)
    values: dict[str, Any] = {
        "status": updated.status.value,
        "body": updated.body,
        "reviewed_by": updated.reviewed_by,
        "approved_body_hash": updated.approved_body_hash,
        "rejection_reason": updated.rejection_reason,
        "version": DraftRecord.version + 1,
        # A queued send was for the draft as it was: any transition ends it.
        **dict.fromkeys(SEND_REQUEST_COLUMNS),
        **(extra or {}),
    }
    result = session.execute(
        update(DraftRecord)
        .where(
            DraftRecord.id == draft.id,
            DraftRecord.org_id == draft.org_id,
            DraftRecord.version == expected_version,
            DraftRecord.status == draft.status,
            *extra_where,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return updated if result.rowcount == 1 else None


def transition_refs(draft: DraftRecord, from_status: str, to_status: str, version: int) -> dict[str, Any]:
    return {
        "org_id": draft.org_id,
        "draft_id": draft.id,
        "message_id": draft.message_id,
        "from_status": from_status,
        "to_status": to_status,
        "version": version,
    }


def _check_version(draft: DraftRecord, expected_version: int) -> None:
    if draft.version != expected_version:
        raise Conflict(f"draft changed (version {draft.version}, expected {expected_version})")


def _acks(flags: list[str], reviewer: str, now: datetime, hash_: str) -> list[dict[str, str]]:
    at = now.astimezone(UTC).isoformat(timespec="seconds")
    return [{"flag": f, "by": reviewer, "at": at, "body_hash": hash_} for f in sorted(flags)]


def _record_acks(session: Session, draft: DraftRecord, reviewer: str, flags: list[str], hash_: str) -> None:
    if not flags:
        return
    record(
        session,
        actor=reviewer,
        action="draft.flags_acknowledged",
        entity=f"draft:{draft.id}",
        refs={
            "org_id": draft.org_id,
            "draft_id": draft.id,
            "flags": sorted(flags),
            "acknowledged_by": reviewer,
            "body_hash": hash_,
        },
    )


def _validate_flags(acknowledged: Iterable[str]) -> list[str]:
    known = {f.value for f in Flag}
    acked = list(dict.fromkeys(acknowledged))
    if unknown := [a for a in acked if a not in known]:
        raise InvalidInput(f"unknown guardrail flag(s): {len(unknown)}")
    return acked


def _finish(session: Session, org_id: str, draft_id: uuid.UUID, changed: bool) -> ReviewResult:
    session.commit()
    return ReviewResult(load_draft(session, org_id, draft_id), changed)


def _lost_race(session: Session, org_id: str, draft_id: uuid.UUID, is_repeat) -> ReviewResult:
    """Zero rows updated: roll back, re-read, and succeed only if the same thing already happened."""
    session.rollback()
    current = load_draft(session, org_id, draft_id)
    if is_repeat(current):
        return ReviewResult(current, False)
    raise Conflict("draft changed meanwhile; reload it")


def approve(
    session: Session,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    acknowledged_flags: Iterable[str],
    now: datetime,
    via: str | None = None,
    sync_crm: bool = False,
) -> ReviewResult:
    """Approve the draft as it is. Every guardrail flag on it must be acknowledged. `via` is a fixed
    word for the audit row, such as "mcp"; it gives no permission. With `sync_crm` the CRM hears of it:
    queued in the same transaction (ADR 0046)."""
    draft = load_draft(session, org_id, draft_id)
    acked = _validate_flags(acknowledged_flags)
    if missing := missing_acks(draft.guardrail_flags, acked):
        raise AcknowledgementRequired(list(draft.guardrail_flags), missing, list(draft.guardrail_reasons), [])

    def is_repeat(d: DraftRecord) -> bool:
        return d.status == DraftStatus.APPROVED and d.approved_body_hash == body_hash(d.body)

    if is_repeat(draft):
        return ReviewResult(draft, False)
    _check_version(draft, expected_version)
    hash_ = body_hash(draft.body)
    flags = list(draft.guardrail_flags)
    try:
        updated = apply(
            session,
            draft,
            Action.APPROVE,
            reviewer,
            expected_version=expected_version,
            now=now,
            extra={
                "approved_by": reviewer,
                "approved_at": now,
                "flag_acks": _acks(flags, reviewer, now, hash_),
            },
        )
    except InvalidTransition as exc:
        raise Conflict(str(exc)) from exc
    if updated is None:
        return _lost_race(session, org_id, draft_id, is_repeat)
    record(
        session,
        actor=reviewer,
        action="draft.approve",
        entity=f"draft:{draft.id}",
        refs={
            **transition_refs(draft, draft.status, updated.status, expected_version + 1),
            "body_hash": hash_,
            "guardrail_flags": flags,
            **({"via": via} if via else {}),
            **({"crm_queued": True} if sync_crm else {}),
        },
    )
    if sync_crm:
        queue_sync(session, org_id=org_id, draft_id=draft.id, now=now)
    _record_acks(session, draft, reviewer, flags, hash_)
    return _finish(session, org_id, draft_id, True)


def edit_and_approve(
    session: Session,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    body: str,
    acknowledged_flags: Iterable[str],
    now: datetime,
    remember: str | None = None,
    via: str | None = None,
    sync_crm: bool = False,
) -> ReviewResult:
    """Replace the body and approve it. The guardrail runs again on the new text; every flag on
    it (including new ones the edit introduced) must be acknowledged. The original is kept.

    `remember` is a note the reviewer chose to keep about this contact (a contact memory of source
    `review_edit`, ADR 0020). Nothing is remembered unless it is given. It is checked before the
    edit changes anything, so a note that is refused (empty, too long, no consent) refuses the
    whole request, and it is written in the same transaction as the edit. A repeated edit
    remembers nothing a second time. `via` and `sync_crm` are as in `approve`.
    """
    if not body or not body.strip():
        raise InvalidInput("the edited body must not be empty")
    if len(body) > MAX_BODY_CHARS:
        raise InvalidInput(f"the edited body must be at most {MAX_BODY_CHARS} characters")
    draft = load_draft(session, org_id, draft_id)
    acked = _validate_flags(acknowledged_flags)
    if remember is not None:
        try:
            memory_service.check_may_remember(
                session,
                org_id=org_id,
                message_id=draft.message_id,
                text=remember,
                source=MemorySource.REVIEW_EDIT,
            )
        except MemoryRefused as exc:
            raise InvalidInput(str(exc)) from exc
    cited = [c["id"] for c in draft.citations]
    guard = check_draft(body, cited, draft.retrieved_passage_ids, category=Category(draft.category))
    flags = [f.value for f in guard.flags]
    new_flags = sorted(set(flags) - set(draft.guardrail_flags))
    if missing := missing_acks(flags, acked):
        raise AcknowledgementRequired(flags, missing, list(guard.reasons), new_flags)

    hash_ = body_hash(body)

    def is_repeat(d: DraftRecord) -> bool:
        return d.status == DraftStatus.EDITED and d.approved_body_hash == hash_ and body_hash(d.body) == hash_

    if is_repeat(draft):
        return ReviewResult(draft, False)
    _check_version(draft, expected_version)
    try:
        updated = apply(
            session,
            draft,
            Action.EDIT,
            reviewer,
            expected_version=expected_version,
            now=now,
            new_body=body,
            extra={
                "approved_by": reviewer,
                "approved_at": now,
                "guardrail_flags": flags,
                "guardrail_reasons": list(guard.reasons),
                "auto_send_allowed": guard.auto_send_allowed,
                "flag_acks": _acks(flags, reviewer, now, hash_),
            },
        )
    except InvalidTransition as exc:
        raise Conflict(str(exc)) from exc
    if updated is None:
        return _lost_race(session, org_id, draft_id, is_repeat)
    record(
        session,
        actor=reviewer,
        action="draft.edit",
        entity=f"draft:{draft.id}",
        payload={"guardrail_reasons": list(guard.reasons)},
        refs={
            **transition_refs(draft, draft.status, updated.status, expected_version + 1),
            "body_hash": hash_,
            "original_body_hash": body_hash(draft.original_body),
            "guardrail_flags": flags,
            "new_flags": new_flags,
            **({"via": via} if via else {}),
            **({"crm_queued": True} if sync_crm else {}),
        },
    )
    if sync_crm:
        queue_sync(session, org_id=org_id, draft_id=draft.id, now=now)
    _record_acks(session, draft, reviewer, flags, hash_)
    if remember is not None:
        memory_service.create_memory(
            session,
            org_id=org_id,
            message_id=draft.message_id,
            text=remember,
            source=MemorySource.REVIEW_EDIT,
            source_ref=draft.id,
            actor=reviewer,
        )
    return _finish(session, org_id, draft_id, True)


def reject(
    session: Session,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    reviewer: str,
    expected_version: int,
    reason: str,
    now: datetime,
) -> ReviewResult:
    """Reject the draft with a reason. A rejected draft can never be sent."""
    draft = load_draft(session, org_id, draft_id)

    def is_repeat(d: DraftRecord) -> bool:
        return d.status == DraftStatus.REJECTED

    if is_repeat(draft):
        return ReviewResult(draft, False)
    _check_version(draft, expected_version)
    try:
        updated = apply(
            session, draft, Action.REJECT, reviewer, expected_version=expected_version, now=now, reason=reason
        )
    except InvalidTransition as exc:
        if draft.status == DraftStatus.PENDING:
            raise InvalidInput(str(exc)) from exc
        raise Conflict(str(exc)) from exc
    if updated is None:
        return _lost_race(session, org_id, draft_id, is_repeat)
    record(
        session,
        actor=reviewer,
        action="draft.reject",
        entity=f"draft:{draft.id}",
        payload={"reason": reason},
        refs=transition_refs(draft, draft.status, updated.status, expected_version + 1),
    )
    return _finish(session, org_id, draft_id, True)
