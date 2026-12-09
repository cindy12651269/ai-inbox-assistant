"""Review service: approve, edit-and-approve, reject with optimistic locking and flag acks."""

from __future__ import annotations

import threading

import pytest

from app.db.base import Base
from app.domain.drafts import body_hash
from app.services import review
from tests.conftest import _sqlite_engine, new_session
from tests.factories import NOW, ORG, OTHER_ORG, OTHER_REVIEWER, REVIEWER, add_draft, audit_rows, reload


def _approve(session, draft, version=1, acks=(), reviewer=REVIEWER, org=ORG):
    return review.approve(
        session,
        org_id=org,
        draft_id=draft.id,
        reviewer=reviewer,
        expected_version=version,
        acknowledged_flags=acks,
        now=NOW,
    )


def _edit(session, draft, body, version=1, acks=()):
    return review.edit_and_approve(
        session,
        org_id=ORG,
        draft_id=draft.id,
        reviewer=REVIEWER,
        expected_version=version,
        body=body,
        acknowledged_flags=acks,
        now=NOW,
    )


def _reject(session, draft, reason="off topic", version=1, reviewer=REVIEWER):
    return review.reject(
        session,
        org_id=ORG,
        draft_id=draft.id,
        reviewer=reviewer,
        expected_version=version,
        reason=reason,
        now=NOW,
    )


def test_approve_binds_hash_bumps_version_and_audits(session):
    draft = add_draft(session)
    result = _approve(session, draft)
    d = result.draft
    assert result.changed and d.status == "approved" and d.version == 2
    assert d.approved_body_hash == body_hash(d.body) and d.approved_by == REVIEWER
    [row] = audit_rows(session, "draft.approve")
    assert row.actor == REVIEWER
    assert row.payload["from_status"] == "pending" and row.payload["to_status"] == "approved"
    assert row.payload["draft_id"] == str(draft.id) and row.payload["org_id"] == ORG


def test_flagged_draft_needs_every_flag_acknowledged(session):
    draft = add_draft(session, flags=["amount", "commitment"])
    with pytest.raises(review.AcknowledgementRequired) as exc:
        _approve(session, draft, acks=["amount"])
    assert exc.value.missing == ["commitment"]
    assert reload(session, draft.id).status == "pending"
    assert audit_rows(session) == []

    d = _approve(session, draft, acks=["amount", "commitment"]).draft
    assert {(a["flag"], a["by"]) for a in d.flag_acks} == {("amount", REVIEWER), ("commitment", REVIEWER)}
    [ack] = audit_rows(session, "draft.flags_acknowledged")
    assert ack.payload["flags"] == ["amount", "commitment"] and ack.payload["acknowledged_by"] == REVIEWER


def test_unknown_flag_name_is_invalid(session):
    draft = add_draft(session)
    with pytest.raises(review.InvalidInput):
        _approve(session, draft, acks=["not-a-flag"])


def test_repeated_approve_is_a_safe_no_op(session):
    draft = add_draft(session)
    _approve(session, draft)
    again = _approve(session, draft, version=1)  # stale version, same request
    assert not again.changed and again.draft.version == 2
    assert len(audit_rows(session, "draft.approve")) == 1


def test_stale_version_conflicts(session):
    draft = add_draft(session)
    with pytest.raises(review.Conflict):
        _approve(session, draft, version=7)


def test_edit_keeps_original_and_rebinds_hash(session):
    draft = add_draft(session)
    original = draft.body
    d = _edit(session, draft, "Thanks, we have passed this on to the team.").draft
    assert d.status == "edited" and d.original_body == original
    assert d.approved_body_hash == body_hash("Thanks, we have passed this on to the team.")
    [row] = audit_rows(session, "draft.edit")
    assert row.payload["new_flags"] == [] and row.payload["body_hash"] == d.approved_body_hash


def test_edit_reruns_guardrail_and_requires_acks_for_new_flags(session):
    draft = add_draft(session)
    body = "We will refund $250 by Friday."
    with pytest.raises(review.AcknowledgementRequired) as exc:
        _edit(session, draft, body)
    assert {"amount", "commitment"} <= set(exc.value.new_flags)
    assert set(exc.value.missing) == set(exc.value.flags)
    assert any("amount" in r for r in exc.value.reasons)
    assert reload(session, draft.id).status == "pending"

    d = _edit(session, draft, body, acks=exc.value.flags).draft
    assert d.status == "edited" and set(d.guardrail_flags) == set(exc.value.flags)
    assert not d.auto_send_allowed
    assert {a["flag"] for a in d.flag_acks} == set(exc.value.flags)
    [row] = audit_rows(session, "draft.edit")
    assert set(row.payload["new_flags"]) == set(exc.value.new_flags)


def test_edit_that_adds_a_flag_needs_only_that_flag_plus_the_existing_ones(session):
    draft = add_draft(session, flags=["restricted_category"], category="quote")
    with pytest.raises(review.AcknowledgementRequired) as exc:
        _edit(session, draft, "It costs $40.", acks=["restricted_category"])
    assert exc.value.missing == ["amount"] and exc.value.new_flags == ["amount"]


@pytest.mark.parametrize("body", ["", "   ", "x" * 5001])
def test_edit_rejects_empty_or_oversized_body(session, body):
    draft = add_draft(session)
    with pytest.raises(review.InvalidInput):
        _edit(session, draft, body)


def test_repeated_identical_edit_is_a_no_op(session):
    draft = add_draft(session)
    _edit(session, draft, "Noted, thank you.")
    again = _edit(session, draft, "Noted, thank you.")
    assert not again.changed and len(audit_rows(session, "draft.edit")) == 1


def test_reject_stores_reason_and_masks_it_in_audit(session):
    draft = add_draft(session)
    d = _reject(session, draft, reason="customer asked to call 415-555-0134 instead").draft
    assert d.status == "rejected" and "415-555-0134" in d.rejection_reason
    [row] = audit_rows(session, "draft.reject")
    assert "415-555-0134" not in row.payload["reason"]


def test_reject_needs_a_reason(session):
    draft = add_draft(session)
    with pytest.raises(review.InvalidInput):
        _reject(session, draft, reason=" ")


@pytest.mark.parametrize("action", ["approve", "edit"])
def test_rejected_draft_cannot_be_approved(session, action):
    draft = add_draft(session)
    _reject(session, draft)
    with pytest.raises(review.Conflict):
        if action == "approve":
            _approve(session, draft, version=2)
        else:
            _edit(session, draft, "x", version=2)


def test_other_org_cannot_see_or_change_a_draft(session):
    draft = add_draft(session)
    with pytest.raises(review.NotFound):
        _approve(session, draft, org=OTHER_ORG)
    with pytest.raises(review.NotFound):
        review.load_draft(session, OTHER_ORG, draft.id)
    assert reload(session, draft.id).status == "pending"


@pytest.fixture
def file_engine(tmp_path):
    engine = _sqlite_engine(f"sqlite+pysqlite:///{tmp_path / 'review.db'}", begin="BEGIN IMMEDIATE")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _race(file_engine, *calls):
    barrier = threading.Barrier(len(calls))
    results, errors = [], []

    def run(call):
        with new_session(file_engine) as s:
            barrier.wait()
            try:
                results.append(call(s))
            except review.Conflict as exc:
                errors.append(exc)

    threads = [threading.Thread(target=run, args=(c,)) for c in calls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results, errors


@pytest.mark.parametrize("round_", range(3))
def test_concurrent_approve_by_two_reviewers_acts_once(file_engine, round_):
    with new_session(file_engine) as s:
        draft = add_draft(s)
    results, errors = _race(
        file_engine,
        lambda s: _approve(s, draft, reviewer=REVIEWER),
        lambda s: _approve(s, draft, reviewer=OTHER_REVIEWER),
    )
    assert errors == [] and sorted(r.changed for r in results) == [False, True]
    with new_session(file_engine) as s:
        assert len(audit_rows(s, "draft.approve")) == 1
        assert reload(s, draft.id).version == 2


@pytest.mark.parametrize("round_", range(3))
def test_concurrent_approve_and_reject_one_wins_one_conflicts(file_engine, round_):
    with new_session(file_engine) as s:
        draft = add_draft(s)
    results, errors = _race(
        file_engine,
        lambda s: _approve(s, draft),
        lambda s: _reject(s, draft, reviewer=OTHER_REVIEWER),
    )
    assert len(results) == 1 and len(errors) == 1
    with new_session(file_engine) as s:
        final = reload(s, draft.id)
        assert final.status in ("approved", "rejected") and final.version == 2
        assert len(audit_rows(s, "draft.approve")) + len(audit_rows(s, "draft.reject")) == 1
