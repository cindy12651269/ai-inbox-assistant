"""Draft review state machine.

A draft can only be sent after a human approved it (as is, or with edits).
Every transition returns an audit event so callers can persist it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum


class DraftStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EDITED = "edited"
    REJECTED = "rejected"
    SENT = "sent"


class Action(StrEnum):
    APPROVE = "approve"
    EDIT = "edit"
    REJECT = "reject"
    SEND = "send"


_ALLOWED: dict[DraftStatus, dict[Action, DraftStatus]] = {
    DraftStatus.PENDING: {
        Action.APPROVE: DraftStatus.APPROVED,
        Action.EDIT: DraftStatus.EDITED,
        Action.REJECT: DraftStatus.REJECTED,
    },
    DraftStatus.APPROVED: {Action.SEND: DraftStatus.SENT},
    DraftStatus.EDITED: {Action.SEND: DraftStatus.SENT},
    DraftStatus.REJECTED: {},
    DraftStatus.SENT: {},
}


class InvalidTransition(ValueError):
    """Raised when an action is not allowed from the current status."""


@dataclass(frozen=True)
class AuditEvent:
    draft_id: str
    action: Action
    from_status: DraftStatus
    to_status: DraftStatus
    actor: str
    at: datetime


@dataclass(frozen=True)
class Draft:
    id: str
    message_id: str
    body: str
    status: DraftStatus = DraftStatus.PENDING
    reviewed_by: str | None = None
    history: tuple[AuditEvent, ...] = field(default_factory=tuple)

    @property
    def can_send(self) -> bool:
        return self.status in (DraftStatus.APPROVED, DraftStatus.EDITED)


def transition(
    draft: Draft,
    action: Action,
    actor: str,
    *,
    new_body: str | None = None,
    now: datetime | None = None,
) -> tuple[Draft, AuditEvent]:
    """Apply ``action`` to ``draft`` and return the new draft plus its audit event."""
    if not actor or not actor.strip():
        raise InvalidTransition("an actor is required for every transition")

    target = _ALLOWED[draft.status].get(action)
    if target is None:
        raise InvalidTransition(f"cannot {action.value} a draft that is {draft.status.value}")

    body = draft.body
    if action is Action.EDIT:
        if new_body is None or not new_body.strip():
            raise InvalidTransition("editing requires a non-empty new body")
        body = new_body
    elif new_body is not None:
        raise InvalidTransition(f"{action.value} does not accept a new body")

    event = AuditEvent(
        draft_id=draft.id,
        action=action,
        from_status=draft.status,
        to_status=target,
        actor=actor,
        at=now or datetime.now(UTC),
    )
    reviewed_by = actor if action in (Action.APPROVE, Action.EDIT, Action.REJECT) else draft.reviewed_by
    updated = replace(
        draft,
        body=body,
        status=target,
        reviewed_by=reviewed_by,
        history=draft.history + (event,),
    )
    return updated, event
