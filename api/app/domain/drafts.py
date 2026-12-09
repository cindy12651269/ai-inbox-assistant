"""Draft review and send state machine (ADR 0007).

    pending ──approve──▶ approved ─┐
       │ ──edit───────▶ edited ───┼─claim_send─▶ sending ──confirm_sent──▶ sent
       └──reject──────▶ rejected  │                 │ ──fail_send──▶ send_failed ─┐
                                  │                 └─mark_unknown─▶ send_unknown │
                    send_failed ──┘  (retry: an explicit reviewer claim_send)    │
                    send_unknown ──confirm_sent──▶ sent                           │
                    send_unknown ──resolve_not_sent──▶ send_failed ◀──────────────┘
                    send_failed ──confirm_sent──▶ sent  (reconcile found the message after all)

Rules that keep the invariants in pure code:

- Only a reviewer (`reviewer:<id>`) may approve, edit, reject, claim a send or resolve a send as
  not sent. A system actor can never start a send, so nothing leaves without a human (A).
- A claim needs an approval hash that matches the current body: approval binds to content.
- `send_failed` means the provider definitely did not accept the message; ambiguous outcomes go
  to `send_unknown`, which can never be claimed again directly (B).

Every transition returns an audit event so callers can persist it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum


class DraftStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EDITED = "edited"
    REJECTED = "rejected"
    SENDING = "sending"
    SENT = "sent"
    SEND_FAILED = "send_failed"
    SEND_UNKNOWN = "send_unknown"


class Action(StrEnum):
    APPROVE = "approve"
    EDIT = "edit"  # edit-and-approve
    REJECT = "reject"
    CLAIM_SEND = "claim_send"
    CONFIRM_SENT = "confirm_sent"
    FAIL_SEND = "fail_send"
    MARK_UNKNOWN = "mark_unknown"
    RESOLVE_NOT_SENT = "resolve_not_sent"


_ALLOWED: dict[DraftStatus, dict[Action, DraftStatus]] = {
    DraftStatus.PENDING: {
        Action.APPROVE: DraftStatus.APPROVED,
        Action.EDIT: DraftStatus.EDITED,
        Action.REJECT: DraftStatus.REJECTED,
    },
    DraftStatus.APPROVED: {Action.CLAIM_SEND: DraftStatus.SENDING},
    DraftStatus.EDITED: {Action.CLAIM_SEND: DraftStatus.SENDING},
    DraftStatus.REJECTED: {},
    DraftStatus.SENDING: {
        Action.CONFIRM_SENT: DraftStatus.SENT,
        Action.FAIL_SEND: DraftStatus.SEND_FAILED,
        Action.MARK_UNKNOWN: DraftStatus.SEND_UNKNOWN,
    },
    DraftStatus.SENT: {},
    DraftStatus.SEND_FAILED: {
        Action.CLAIM_SEND: DraftStatus.SENDING,
        Action.CONFIRM_SENT: DraftStatus.SENT,
    },
    DraftStatus.SEND_UNKNOWN: {
        Action.CONFIRM_SENT: DraftStatus.SENT,
        Action.RESOLVE_NOT_SENT: DraftStatus.SEND_FAILED,
    },
}

# Actions only a human reviewer may take.
REVIEWER_ACTIONS = frozenset(
    {Action.APPROVE, Action.EDIT, Action.REJECT, Action.CLAIM_SEND, Action.RESOLVE_NOT_SENT}
)
SENDABLE = frozenset({DraftStatus.APPROVED, DraftStatus.EDITED, DraftStatus.SEND_FAILED})
REVIEWER_PREFIX = "reviewer:"
SYSTEM_PREFIX = "system:"
MAX_REJECTION_REASON = 1000


class InvalidTransition(ValueError):
    """Raised when an action is not allowed from the current status (or by this actor)."""


def allowed_actions(status: DraftStatus) -> frozenset[Action]:
    return frozenset(_ALLOWED[status])


def target_status(status: DraftStatus, action: Action) -> DraftStatus | None:
    return _ALLOWED[status].get(action)


def body_hash(body: str) -> str:
    """SHA-256 of the UTF-8 body: what an approval is bound to."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def is_reviewer(actor: str) -> bool:
    return actor.startswith(REVIEWER_PREFIX) and len(actor) > len(REVIEWER_PREFIX)


def missing_acks(flags: Iterable[str], acknowledged: Iterable[str]) -> list[str]:
    """Guardrail flags that were not acknowledged, sorted."""
    return sorted(set(flags) - set(acknowledged))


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
    approved_body_hash: str | None = None
    rejection_reason: str | None = None
    history: tuple[AuditEvent, ...] = field(default_factory=tuple)

    @property
    def can_send(self) -> bool:
        """Whether a reviewer may claim a send now: sendable status and the approval still matches."""
        return self.status in SENDABLE and self.approved_body_hash == body_hash(self.body)


def transition(
    draft: Draft,
    action: Action,
    actor: str,
    *,
    new_body: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> tuple[Draft, AuditEvent]:
    """Apply ``action`` to ``draft`` and return the new draft plus its audit event."""
    if not actor or not actor.strip():
        raise InvalidTransition("an actor is required for every transition")
    if action in REVIEWER_ACTIONS and not is_reviewer(actor):
        raise InvalidTransition(f"only a reviewer may {action.value} a draft")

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

    rejection_reason = draft.rejection_reason
    if action is Action.REJECT:
        if reason is None or not reason.strip():
            raise InvalidTransition("rejecting requires a reason")
        if len(reason) > MAX_REJECTION_REASON:
            raise InvalidTransition(f"the reason must be at most {MAX_REJECTION_REASON} characters")
        rejection_reason = reason
    elif reason is not None:
        raise InvalidTransition(f"{action.value} does not accept a reason")

    approved_hash = draft.approved_body_hash
    if action in (Action.APPROVE, Action.EDIT):
        approved_hash = body_hash(body)
    if action is Action.CLAIM_SEND and draft.approved_body_hash != body_hash(draft.body):
        raise InvalidTransition("the body no longer matches the approved text")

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
        approved_body_hash=approved_hash,
        rejection_reason=rejection_reason,
        history=draft.history + (event,),
    )
    return updated, event
