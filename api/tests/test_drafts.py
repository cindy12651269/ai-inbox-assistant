from datetime import UTC, datetime

import pytest

from app.domain.drafts import Action, Draft, DraftStatus, InvalidTransition, transition

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


def new_draft() -> Draft:
    return Draft(id="d1", message_id="m1", body="Hi, thanks for reaching out.")


def test_pending_draft_cannot_be_sent():
    with pytest.raises(InvalidTransition):
        transition(new_draft(), Action.SEND, "cindy")


def test_approve_then_send():
    draft, event = transition(new_draft(), Action.APPROVE, "cindy", now=NOW)
    assert draft.status is DraftStatus.APPROVED and draft.can_send
    assert draft.reviewed_by == "cindy"
    assert event.from_status is DraftStatus.PENDING and event.to_status is DraftStatus.APPROVED

    sent, _ = transition(draft, Action.SEND, "system", now=NOW)
    assert sent.status is DraftStatus.SENT
    assert sent.reviewed_by == "cindy"
    assert [e.action for e in sent.history] == [Action.APPROVE, Action.SEND]


def test_edit_replaces_body_and_allows_send():
    draft, _ = transition(new_draft(), Action.EDIT, "cindy", new_body="Updated reply")
    assert draft.body == "Updated reply" and draft.can_send


@pytest.mark.parametrize("body", [None, "", "   "])
def test_edit_requires_body(body):
    with pytest.raises(InvalidTransition):
        transition(new_draft(), Action.EDIT, "cindy", new_body=body)


def test_approve_rejects_new_body():
    with pytest.raises(InvalidTransition):
        transition(new_draft(), Action.APPROVE, "cindy", new_body="sneaky change")


def test_rejected_is_final():
    draft, _ = transition(new_draft(), Action.REJECT, "cindy")
    assert not draft.can_send
    for action in Action:
        with pytest.raises(InvalidTransition):
            transition(draft, action, "cindy", new_body="x" if action is Action.EDIT else None)


def test_sent_cannot_be_sent_twice():
    draft, _ = transition(new_draft(), Action.APPROVE, "cindy")
    sent, _ = transition(draft, Action.SEND, "system")
    with pytest.raises(InvalidTransition):
        transition(sent, Action.SEND, "system")


@pytest.mark.parametrize("actor", ["", "  "])
def test_actor_required(actor):
    with pytest.raises(InvalidTransition):
        transition(new_draft(), Action.APPROVE, actor)
