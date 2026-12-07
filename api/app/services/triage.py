"""Run the triage flow on stored messages and persist pending drafts with their audit trail."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import DraftRecord, Message
from app.domain.drafts import DraftStatus
from app.domain.ids import is_valid_org_id
from app.flow.graph import build_graph
from app.flow.state import AuditBuffer, FlowDeps, MessageView, TriageState

NEW, PROCESSING = "new", "processing"
DRAFTED, NEEDS_HUMAN, SKIPPED, FAILED = "drafted", "needs_human", "skipped", "failed"

# A run claims its message before the first LLM call. A claim older than this is treated as left
# behind by a crashed run and may be taken over. It is far above one run's worst case (three LLM
# calls at LLM_TIMEOUT_SECONDS=60 each), so a live run is never taken over in practice; if one
# were, its write is refused (ClaimLostError) and the unique drafts.message_id still holds.
CLAIM_LEASE = timedelta(minutes=10)


class ClaimLostError(RuntimeError):
    """The run's claim on the message was taken over before it could store its outcome."""


@dataclass(frozen=True)
class TriageResult:
    message_id: uuid.UUID
    outcome: str  # DRAFTED, NEEDS_HUMAN, SKIPPED (claimed or triaged already) or FAILED (triage_new)
    draft_id: uuid.UUID | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _claimable(now: datetime):
    """`new`, or `processing` with a claim older than the lease."""
    return or_(
        Message.triage_status == NEW,
        and_(Message.triage_status == PROCESSING, Message.triage_claimed_at < now - CLAIM_LEASE),
    )


def _claim(session: Session, message: Message, claimed_at: datetime, actor: str) -> bool:
    """Atomically move the message to `processing`, audit it and commit. False if another run
    holds it or it is already triaged (nothing is written then).

    Each UPDATE has the expected status in its WHERE clause: of two concurrent runs, the database
    lets exactly one change the row; the other sees zero rows updated.
    """
    try:
        return _try_claim(session, message, claimed_at, actor)
    except Exception:
        session.rollback()  # never leave the caller's session in a failed transaction
        raise


def _try_claim(session: Session, message: Message, claimed_at: datetime, actor: str) -> bool:
    stale = and_(Message.triage_status == PROCESSING, Message.triage_claimed_at < claimed_at - CLAIM_LEASE)
    for from_status, condition in ((NEW, Message.triage_status == NEW), (PROCESSING, stale)):
        result = session.execute(
            update(Message)
            .where(Message.id == message.id, condition)
            .values(triage_status=PROCESSING, triage_claimed_at=claimed_at)
            .execution_options(synchronize_session="fetch")
        )
        if result.rowcount == 1:
            record(
                session,
                actor=actor,
                action="triage.claim",
                entity=f"message:{message.id}",
                refs={
                    "org_id": message.org_id,
                    "message_id": message.id,
                    "from_status": from_status,
                    "to_status": PROCESSING,
                    "claimed_at": claimed_at,
                    "stale_claim_taken_over": from_status == PROCESSING,
                },
            )
            session.commit()
            return True
    session.rollback()
    return False


def _record_skip(session: Session, message: Message, actor: str) -> None:
    """Commit a `triage.skipped` row for a run that lost the claim: it made no LLM call."""
    try:
        status = session.scalar(select(Message.triage_status).where(Message.id == message.id))
        record(
            session,
            actor=actor,
            action="triage.skipped",
            entity=f"message:{message.id}",
            refs={
                "org_id": message.org_id,
                "message_id": message.id,
                "status": status,
                "reason": "already_claimed" if status == PROCESSING else "already_triaged",
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise


def _set_status(session: Session, message_id: uuid.UUID, claimed_at: datetime, status: str) -> bool:
    """Move a message this run still holds out of `processing`. False if the claim was lost."""
    result = session.execute(
        update(Message)
        .where(
            Message.id == message_id,
            Message.triage_status == PROCESSING,
            Message.triage_claimed_at == claimed_at,
        )
        .values(triage_status=status, triage_claimed_at=None)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount == 1


def _persist(
    session: Session, message: Message, state: TriageState, deps: FlowDeps, claimed_at: datetime
) -> TriageResult:
    """Add the run's outcome (draft or needs_human) and its state-change audit row to the session.

    Raises ClaimLostError if another run took the message over meanwhile.
    """
    refs_base = {"org_id": message.org_id, "message_id": message.id, "from_status": PROCESSING}

    def move_to(status: str) -> None:
        if not _set_status(session, message.id, claimed_at, status):
            raise ClaimLostError("the claim on the message was taken over by another run")

    if state["outcome"] == "needs_human":
        move_to(NEEDS_HUMAN)
        record(
            session,
            actor=deps.actor,
            action="triage.needs_human",
            entity=f"message:{message.id}",
            payload={"reason": state["failure"]},
            refs={**refs_base, "to_status": NEEDS_HUMAN, "failed_step": state["failed_step"]},
        )
        return TriageResult(message.id, NEEDS_HUMAN)

    reply, guard = state["draft"], state["guardrail"]
    by_id = {p.id: p for p in state["passages"]}
    # Only passages that were really retrieved become citations; others are a guardrail flag.
    citations = [{"id": pid, "source": by_id[pid].source} for pid in reply.cited_passage_ids if pid in by_id]
    draft = DraftRecord(
        id=state["draft_id"],
        org_id=message.org_id,
        message_id=message.id,
        status=DraftStatus.PENDING.value,
        body=reply.body,
        category=state["classification"].category.value,
        category_confidence=state["classification"].confidence,
        urgency=state["urgency"].level.value,
        citations=citations,
        guardrail_flags=[f.value for f in guard.flags],
        guardrail_reasons=list(guard.reasons),
        auto_send_allowed=guard.auto_send_allowed,
        model=state["draft_model"],
    )
    session.add(draft)
    move_to(DRAFTED)  # flushes the draft first: a draft from another run fails the unique key
    record(
        session,
        actor=deps.actor,
        action="draft.create",
        entity=f"draft:{draft.id}",
        refs={
            **refs_base,
            "to_status": DRAFTED,
            "draft_id": draft.id,
            "draft_status": draft.status,
            "category": draft.category,
            "urgency": draft.urgency,
            "auto_send_allowed": draft.auto_send_allowed,
            "guardrail_flags": draft.guardrail_flags,
            "cited_passage_ids": [c["id"] for c in citations],
        },
    )
    return TriageResult(message.id, DRAFTED, draft.id)


def _write_buffered(session: Session, audit: AuditBuffer) -> None:
    for entry in audit.entries:
        record(session, **entry)


def triage_message(session: Session, message_id: uuid.UUID, deps: FlowDeps) -> TriageResult:
    """Run the flow on one stored message and commit the outcome with its full audit trail.

    The run first claims the message (`new` -> `processing`, committed) so that two concurrent
    runs never both call the LLM. If the claim fails (another run holds it, or it is already
    triaged), a `triage.skipped` audit row is committed and SKIPPED is returned without any LLM
    call. A `processing` claim older than CLAIM_LEASE (a crashed run) is taken over.

    On success the draft (or the needs_human status), the message status and every audit row
    commit together.

    If the run raises (an LLM or retrieval error, a database error, a lost claim), nothing from
    the run is kept except its audit trail: after the rollback, the message goes back to `new` (if
    this run still holds it), the buffered `llm.call` rows and a `triage.failed` row are committed
    and the error is re-raised. The next run retries it. Retries and fallback to a human are 1.11.

    Raises LookupError if the message does not exist.
    """
    message = session.get(Message, message_id)
    if message is None:
        raise LookupError("message not found")
    claimed_at = _now()
    if not _claim(session, message, claimed_at, deps.actor):
        _record_skip(session, message, deps.actor)
        return TriageResult(message.id, SKIPPED)

    view = MessageView(message.id, message.org_id, message.sender, message.subject, message.body)
    audit = AuditBuffer()
    try:
        state: TriageState = build_graph(deps, audit).invoke({"message": view})
        result = _persist(session, message, state, deps, claimed_at)
        _write_buffered(session, audit)
        session.commit()
        return result
    except Exception as exc:
        cleanup = "rollback"
        try:
            # Same pattern as ingest: a failing rollback or audit write never hides the original
            # error, and no audit write is attempted on a session in an unknown state.
            session.rollback()
            cleanup = "release of the claim"
            released = _set_status(session, view.id, claimed_at, NEW)  # False: taken over
            cleanup = "audit write of triage.failed"
            _write_buffered(session, audit)
            record(
                session,
                actor=deps.actor,
                action="triage.failed",
                entity=f"message:{view.id}",
                refs={
                    "org_id": view.org_id,
                    "message_id": view.id,
                    "error": type(exc).__name__,
                    "from_status": PROCESSING,
                    "to_status": NEW if released else None,
                },
            )
            session.commit()
        except Exception as cleanup_exc:
            exc.add_note(f"{cleanup} after the error also failed: {type(cleanup_exc).__name__}")
            if cleanup != "rollback":
                try:
                    session.rollback()
                except Exception as rollback_exc:
                    exc.add_note(f"rollback after that also failed: {type(rollback_exc).__name__}")
            raise exc from cleanup_exc
        raise


def triage_new(
    session: Session, deps: FlowDeps, *, org_id: str, limit: int | None = None
) -> list[TriageResult]:
    """Triage every `new` message of an org, oldest first, plus any whose claim is older than
    CLAIM_LEASE (left behind by a crashed run).

    A message whose run raises is reported as FAILED (its `triage.failed` audit row is already
    committed) and the loop moves on, so one message that always fails cannot block the rest.
    It stays `new` and is tried again on the next run; retries and fallback to a human are 1.11.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    query = (
        select(Message.id)
        .where(Message.org_id == org_id, _claimable(_now()))
        .order_by(Message.received_at, Message.id)
        .limit(limit)
    )
    results: list[TriageResult] = []
    for mid in list(session.scalars(query)):
        try:
            results.append(triage_message(session, mid, deps))
        except Exception:
            results.append(TriageResult(mid, FAILED))
    return results
