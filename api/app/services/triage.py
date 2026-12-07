"""Run the triage flow on stored messages and persist pending drafts with their audit trail."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import DraftRecord, Message
from app.domain.drafts import DraftStatus
from app.domain.ids import is_valid_org_id
from app.flow.graph import build_graph
from app.flow.state import AuditBuffer, FlowDeps, MessageView, TriageState

NEW, DRAFTED, NEEDS_HUMAN, SKIPPED, FAILED = "new", "drafted", "needs_human", "skipped", "failed"


@dataclass(frozen=True)
class TriageResult:
    message_id: uuid.UUID
    outcome: str  # DRAFTED, NEEDS_HUMAN, SKIPPED (already triaged) or FAILED (triage_new only)
    draft_id: uuid.UUID | None = None


def _persist(session: Session, message: Message, state: TriageState, deps: FlowDeps) -> TriageResult:
    """Add the run's outcome (draft or needs_human) and its state-change audit row to the session."""
    refs_base = {"org_id": message.org_id, "message_id": message.id, "from_status": NEW}
    if state["outcome"] == "needs_human":
        message.triage_status = NEEDS_HUMAN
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
    message.triage_status = DRAFTED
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

    Only messages with `triage_status == "new"` are processed; any other status returns SKIPPED
    and changes nothing. On success the draft (or the needs_human status), the message status and
    every audit row commit together.

    If the run raises (an LLM or retrieval error, a database error), nothing from the run is kept
    except its audit trail: after the rollback, the buffered `llm.call` rows and a `triage.failed`
    row are committed and the error is re-raised. The message stays `new`, so the next run retries
    it. Retries and fallback to a human are task 1.11.

    Raises LookupError if the message does not exist.
    """
    message = session.get(Message, message_id)
    if message is None:
        raise LookupError("message not found")
    if message.triage_status != NEW:
        return TriageResult(message.id, SKIPPED)

    view = MessageView(message.id, message.org_id, message.sender, message.subject, message.body)
    audit = AuditBuffer()
    try:
        state: TriageState = build_graph(deps, audit).invoke({"message": view})
        result = _persist(session, message, state, deps)
        _write_buffered(session, audit)
        session.commit()
        return result
    except Exception as exc:
        cleanup = "rollback"
        try:
            # Same pattern as ingest: a failing rollback or audit write never hides the original
            # error, and no audit write is attempted on a session in an unknown state.
            session.rollback()
            cleanup = "audit write of triage.failed"
            _write_buffered(session, audit)
            record(
                session,
                actor=deps.actor,
                action="triage.failed",
                entity=f"message:{view.id}",
                refs={"org_id": view.org_id, "message_id": view.id, "error": type(exc).__name__},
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
    """Triage every `new` message of an org, oldest first.

    A message whose run raises is reported as FAILED (its `triage.failed` audit row is already
    committed) and the loop moves on, so one message that always fails cannot block the rest.
    It stays `new` and is tried again on the next run; retries and fallback to a human are 1.11.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    query = (
        select(Message.id)
        .where(Message.org_id == org_id, Message.triage_status == NEW)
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
