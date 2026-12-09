"""Draft state machine: every allowed and every forbidden transition (ADR 0007)."""

from datetime import UTC, datetime

import pytest

from app.domain.drafts import (
    REVIEWER_ACTIONS,
    SENDABLE,
    Action,
    Draft,
    DraftStatus,
    InvalidTransition,
    allowed_actions,
    body_hash,
    is_reviewer,
    missing_acks,
    transition,
)

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
REVIEWER = "reviewer:ana"
SYSTEM = "system:send"
BODY = "Hi, thanks for reaching out."

ALLOWED = {
    (DraftStatus.PENDING, Action.APPROVE): DraftStatus.APPROVED,
    (DraftStatus.PENDING, Action.EDIT): DraftStatus.EDITED,
    (DraftStatus.PENDING, Action.REJECT): DraftStatus.REJECTED,
    (DraftStatus.APPROVED, Action.CLAIM_SEND): DraftStatus.SENDING,
    (DraftStatus.EDITED, Action.CLAIM_SEND): DraftStatus.SENDING,
    (DraftStatus.SENDING, Action.CONFIRM_SENT): DraftStatus.SENT,
    (DraftStatus.SENDING, Action.FAIL_SEND): DraftStatus.SEND_FAILED,
    (DraftStatus.SENDING, Action.MARK_UNKNOWN): DraftStatus.SEND_UNKNOWN,
    (DraftStatus.SEND_FAILED, Action.CLAIM_SEND): DraftStatus.SENDING,
    (DraftStatus.SEND_FAILED, Action.CONFIRM_SENT): DraftStatus.SENT,
    (DraftStatus.SEND_UNKNOWN, Action.CONFIRM_SENT): DraftStatus.SENT,
    (DraftStatus.SEND_UNKNOWN, Action.RESOLVE_NOT_SENT): DraftStatus.SEND_FAILED,
}
ALL_PAIRS = [(s, a) for s in DraftStatus for a in Action]


def draft_in(status: DraftStatus) -> Draft:
    approved = None if status in (DraftStatus.PENDING, DraftStatus.REJECTED) else body_hash(BODY)
    return Draft(id="d1", message_id="m1", body=BODY, status=status, approved_body_hash=approved)


def kwargs_for(action: Action) -> dict:
    if action is Action.EDIT:
        return {"new_body": "Updated reply"}
    if action is Action.REJECT:
        return {"reason": "wrong tone"}
    return {}


def actor_for(action: Action) -> str:
    return REVIEWER if action in REVIEWER_ACTIONS else SYSTEM


@pytest.mark.parametrize(("status", "action"), [p for p in ALL_PAIRS if p in ALLOWED])
def test_allowed_transition(status, action):
    updated, event = transition(draft_in(status), action, actor_for(action), now=NOW, **kwargs_for(action))
    assert updated.status is ALLOWED[(status, action)]
    assert (event.from_status, event.to_status, event.action) == (status, updated.status, action)
    assert updated.history == (event,)


@pytest.mark.parametrize(("status", "action"), [p for p in ALL_PAIRS if p not in ALLOWED])
def test_forbidden_transition(status, action):
    with pytest.raises(InvalidTransition):
        transition(draft_in(status), action, actor_for(action), now=NOW, **kwargs_for(action))


def test_matrix_matches_the_module():
    assert {(s, a) for s in DraftStatus for a in allowed_actions(s)} == set(ALLOWED)


@pytest.mark.parametrize("action", sorted(REVIEWER_ACTIONS))
@pytest.mark.parametrize("actor", ["system:send", "agent:triage", "reviewer:", "ana"])
def test_only_a_reviewer_may_take_reviewer_actions(action, actor):
    status = next(s for (s, a) in ALLOWED if a is action)
    with pytest.raises(InvalidTransition, match="only a reviewer"):
        transition(draft_in(status), action, actor, **kwargs_for(action))


def test_system_can_never_start_a_send():
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.APPROVED), Action.CLAIM_SEND, SYSTEM)


@pytest.mark.parametrize("actor", ["", "  "])
def test_actor_required(actor):
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.PENDING), Action.APPROVE, actor)


def test_approve_binds_the_body_hash_and_records_the_reviewer():
    draft, _ = transition(Draft(id="d1", message_id="m1", body=BODY), Action.APPROVE, REVIEWER, now=NOW)
    assert draft.approved_body_hash == body_hash(BODY)
    assert draft.reviewed_by == REVIEWER and draft.can_send


def test_edit_replaces_body_and_binds_the_new_hash():
    draft, _ = transition(Draft(id="d1", message_id="m1", body=BODY), Action.EDIT, REVIEWER, new_body="New")
    assert draft.body == "New" and draft.approved_body_hash == body_hash("New") and draft.can_send


@pytest.mark.parametrize("body", [None, "", "   "])
def test_edit_requires_body(body):
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.PENDING), Action.EDIT, REVIEWER, new_body=body)


def test_approve_rejects_new_body():
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.PENDING), Action.APPROVE, REVIEWER, new_body="sneaky change")


@pytest.mark.parametrize("reason", [None, "", "  ", "x" * 1001])
def test_reject_requires_a_bounded_reason(reason):
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.PENDING), Action.REJECT, REVIEWER, reason=reason)


def test_reason_only_on_reject():
    with pytest.raises(InvalidTransition):
        transition(draft_in(DraftStatus.PENDING), Action.APPROVE, REVIEWER, reason="why")


def test_claim_refuses_a_body_that_no_longer_matches_the_approval():
    tampered = Draft(
        id="d1",
        message_id="m1",
        body="changed",
        status=DraftStatus.APPROVED,
        approved_body_hash=body_hash(BODY),
    )
    assert not tampered.can_send
    with pytest.raises(InvalidTransition, match="approved text"):
        transition(tampered, Action.CLAIM_SEND, REVIEWER)


def test_claim_refuses_a_draft_never_approved():
    unapproved = Draft(id="d1", message_id="m1", body=BODY, status=DraftStatus.APPROVED)
    with pytest.raises(InvalidTransition):
        transition(unapproved, Action.CLAIM_SEND, REVIEWER)


@pytest.mark.parametrize("status", [DraftStatus.REJECTED, DraftStatus.SENT])
def test_final_states_accept_nothing(status):
    assert allowed_actions(status) == frozenset()


def test_send_unknown_can_never_be_claimed_directly():
    assert Action.CLAIM_SEND not in allowed_actions(DraftStatus.SEND_UNKNOWN)
    assert DraftStatus.SEND_UNKNOWN not in SENDABLE


def test_helpers():
    assert is_reviewer("reviewer:ana") and not is_reviewer("reviewer:") and not is_reviewer("system:x")
    assert missing_acks(["amount", "commitment"], ["amount", "extra"]) == ["commitment"]
    assert body_hash("a") != body_hash("a ")
