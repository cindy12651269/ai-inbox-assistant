"""Run the triage flow on stored messages and persist pending drafts with their audit trail."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import AuditLog, DraftRecord, Message
from app.domain.drafts import DraftStatus
from app.domain.ids import is_valid_org_id
from app.domain.triage import UrgencyLevel
from app.flow.graph import build_graph
from app.flow.state import AuditBuffer, ClaimLostError, FlowDeps, MessageView, TriageState
from app.services.billing import count_message, counted_messages
from app.services.notify import notify_task
from app.services.tasks import create_urgent_task
from app.services.triage_steps import delete_steps

NEW, PROCESSING = "new", "processing"
CITATION_TEXT_MAX = 2000
DRAFTED, NEEDS_HUMAN, SKIPPED, FAILED = "drafted", "needs_human", "skipped", "failed"
CAPPED = "capped"  # the org's monthly cap is reached; the message is left as it was
CLAIMED, LOST = "claimed", "lost"

# A run claims its message before the first LLM call. A claim older than `deps.claim_lease` is
# treated as left behind by a crashed run and may be taken over. The lease is derived from
# LLM_TIMEOUT_SECONDS (flow.state.claim_lease_for), so a live run is never taken over in practice;
# if one were, its write is refused (ClaimLostError) and the unique drafts.message_id still holds.


@dataclass(frozen=True)
class TriageResult:
    message_id: uuid.UUID
    outcome: str  # DRAFTED, NEEDS_HUMAN, SKIPPED (claimed or triaged already), CAPPED, or
    # FAILED (triage_new)
    draft_id: uuid.UUID | None = None
    model_calls: int = 0  # model calls of this run that were answered; 0 if every step was reused


def _now() -> datetime:
    return datetime.now(UTC)


def _stale(now: datetime, lease: timedelta):
    return and_(Message.triage_status == PROCESSING, Message.triage_claimed_at < now - lease)


def _claimable(now: datetime, lease: timedelta):
    """`new`, or `processing` with a claim older than the lease."""
    return or_(Message.triage_status == NEW, _stale(now, lease))


def _claim(session: Session, message: Message, claimed_at: datetime, deps: FlowDeps) -> str:
    """Atomically move the message to `processing`, count it against the org's cap, audit and
    commit: CLAIMED. LOST if another run holds it or it is already triaged (nothing is written).
    CAPPED if the cap has no room for it: the claim is undone and only `triage.capped` is written.

    Each UPDATE has the expected status in its WHERE clause: of two concurrent runs, the database
    lets exactly one change the row; the other sees zero rows updated.
    """
    try:
        return _try_claim(session, message, claimed_at, deps)
    except Exception:
        session.rollback()  # never leave the caller's session in a failed transaction
        raise


def _try_claim(session: Session, message: Message, claimed_at: datetime, deps: FlowDeps) -> str:
    stale = _stale(claimed_at, deps.claim_lease)
    for from_status, condition in ((NEW, Message.triage_status == NEW), (PROCESSING, stale)):
        result = session.execute(
            update(Message)
            .where(Message.id == message.id, condition)
            .values(triage_status=PROCESSING, triage_claimed_at=claimed_at)
            .execution_options(synchronize_session="fetch")
        )
        if result.rowcount == 1:
            # After the claim: a run that lost it, or found the message triaged, counts nothing.
            over = count_message(session, message.org_id, message.id, claimed_at)
            if over is not None:
                session.rollback()
                record(
                    session,
                    actor=deps.actor,
                    action="triage.capped",
                    entity=f"message:{message.id}",
                    refs={
                        "org_id": message.org_id,
                        "message_id": message.id,
                        "used": over.used,
                        "cap": over.cap,
                    },
                )
                session.commit()
                return CAPPED
            record(
                session,
                actor=deps.actor,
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
            return CLAIMED
    session.rollback()
    return LOST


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
                "reason": _skip_reason(status),
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise


def _skip_reason(status: str | None) -> str:
    """Why the claim failed, from the status read just after it. Read in a later transaction, so
    the other run may already have released the message back to `new`."""
    if status == PROCESSING:
        return "already_claimed"
    if status in (DRAFTED, NEEDS_HUMAN):
        return "already_triaged"
    return "lost_claim_race"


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
        # The outcome is stored: the steps of this and any earlier run have served their purpose.
        delete_steps(session, message.org_id, message.id)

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
    # The passage text is snapshotted (capped) so the reviewer sees what the draft relied on.
    citations = [
        {"id": pid, "source": by_id[pid].source, "text": by_id[pid].text[:CITATION_TEXT_MAX]}
        for pid in reply.cited_passage_ids
        if pid in by_id
    ]
    draft = DraftRecord(
        id=state["draft_id"],
        org_id=message.org_id,
        message_id=message.id,
        status=DraftStatus.PENDING.value,
        body=reply.body,
        original_body=reply.body,
        retrieved_passage_ids=list(by_id),
        flag_acks=[],
        version=1,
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


def _write_buffered_skipping_failures(session: Session, audit: AuditBuffer) -> int:
    """Write each buffered entry in its own savepoint; return how many could not be written. Used
    only after a full write failed, so every billed `llm.call` that can be recorded still is."""
    dropped = 0
    for entry in _unwritten(session, audit):
        try:
            with session.begin_nested():
                _write(session, audit, entry)
        except Exception:
            dropped += 1
    return dropped


def _write_buffered(session: Session, audit: AuditBuffer) -> None:
    for entry in _unwritten(session, audit):
        _write(session, audit, entry)


def _write(session: Session, audit: AuditBuffer, entry: dict) -> None:
    """Record one entry under a fixed id. A commit that fails may still have been applied, so from
    now on the entry is looked for before it is written again."""
    row_id = entry.setdefault("row_id", uuid.uuid4())
    record(session, **entry)
    audit.unsure.add(row_id)


def _unwritten(session: Session, audit: AuditBuffer):
    """The buffered entries, without any that an earlier write stored although it reported a
    failure: one model call is one `llm.call` row."""
    for entry in audit.entries:
        row_id = entry.get("row_id")
        if row_id in audit.unsure and session.get(AuditLog, row_id) is not None:
            continue
        yield entry


def triage_message(session: Session, message_id: uuid.UUID, deps: FlowDeps) -> TriageResult:
    """Run the flow on one stored message and commit the outcome with its full audit trail.

    The run first claims the message (`new` -> `processing`, committed) so that two concurrent
    runs never both call the LLM. If the claim fails (another run holds it, or it is already
    triaged), a `triage.skipped` audit row is committed and SKIPPED is returned without any LLM
    call. A `processing` claim older than `deps.claim_lease` (a crashed run) is taken over. If the
    org's monthly cap has no room for the message, CAPPED is returned, also without any LLM call.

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
    _check_knowledge_base(session, deps, message.org_id)
    claimed_at = _now()
    claim = _claim(session, message, claimed_at, deps)
    if claim == CAPPED:
        return TriageResult(message.id, CAPPED)
    if claim == LOST:
        _record_skip(session, message, deps.actor)
        return TriageResult(message.id, SKIPPED)

    view = MessageView(
        message.id, message.org_id, message.sender, message.subject, message.body, message.source
    )
    audit = AuditBuffer()
    try:
        state: TriageState = build_graph(deps, audit, claimed_at).invoke({"message": view})
        result = _persist(session, message, state, deps, claimed_at)
        _write_buffered(session, audit)
        session.commit()
    except Exception as exc:
        _clean_up_failed_run(session, view, audit, deps, claimed_at, exc)
        raise
    _notify_urgent(session, view, state, deps)
    return replace(result, model_calls=audit.replies)


def _notify_urgent(session: Session, view: MessageView, state: TriageState, deps: FlowDeps) -> None:
    """After the outcome is committed: an urgent message (drafted or not) gets one task and one
    notice. Never raises: intake and triage never fail because of Slack or the task table."""
    urgency = state.get("urgency")
    if deps.notifier is None or urgency is None or urgency.level is not UrgencyLevel.URGENT:
        return
    try:
        task, _ = create_urgent_task(session, org_id=view.org_id, message_id=view.id, actor=deps.actor)
        session.commit()
    except Exception:
        session.rollback()
        return
    notify_task(session, deps.notifier, task, link_base=deps.notice_link_base)


def _failed_row(view: MessageView, deps: FlowDeps, exc: Exception, released: bool, **extra) -> dict:
    return {
        "actor": deps.actor,
        "action": "triage.failed",
        "entity": f"message:{view.id}",
        "refs": {
            "org_id": view.org_id,
            "message_id": view.id,
            "error": type(exc).__name__,
            "from_status": PROCESSING,
            "to_status": NEW if released else None,  # None: another run took the message over
            **extra,
        },
    }


def _clean_up_failed_run(
    session: Session,
    view: MessageView,
    audit: AuditBuffer,
    deps: FlowDeps,
    claimed_at: datetime,
    exc: Exception,
) -> None:
    """After a failed run: roll back, release the claim, keep the audit trail. Never raises; any
    cleanup failure is attached to `exc` as a note (same pattern as ingest).

    If the full cleanup fails (e.g. one buffered entry cannot be written), a minimal one is tried:
    the release, every buffered entry that can be written (each in a savepoint), and a
    `triage.failed` row marked `audit_incomplete` with the number dropped. So the message is never
    left claimed until the lease runs out, and the failure and the billed calls stay on record.
    """
    try:
        session.rollback()
    except Exception as rollback_exc:
        # Session state unknown: no audit write is attempted on it.
        exc.add_note(f"rollback after the error also failed: {type(rollback_exc).__name__}")
        return
    try:
        released = _set_status(session, view.id, claimed_at, NEW)
        _write_buffered(session, audit)
        record(session, **_failed_row(view, deps, exc, released))
        session.commit()
        return
    except Exception as cleanup_exc:
        exc.add_note(
            f"audit write of triage.failed after the error also failed: {type(cleanup_exc).__name__}"
        )
    try:
        session.rollback()
        released = _set_status(session, view.id, claimed_at, NEW)
        dropped = _write_buffered_skipping_failures(session, audit)
        record(
            session,
            **_failed_row(view, deps, exc, released, audit_incomplete=True, audit_entries_dropped=dropped),
        )
        session.commit()
    except Exception as minimal_exc:
        exc.add_note(f"minimal cleanup also failed: {type(minimal_exc).__name__}")
        try:
            session.rollback()
        except Exception as rollback_exc:
            exc.add_note(f"rollback after that also failed: {type(rollback_exc).__name__}")


def _check_knowledge_base(session: Session, deps: FlowDeps, org_id: str) -> None:
    """Fail before the claim and before any LLM call if the knowledge base cannot be searched (it was
    embedded with another model). The message stays `new`; the error says why."""
    check = getattr(deps.kb, "check_ready", None)
    if check is not None:
        session.rollback()  # the check reads on its own connection: hold no transaction meanwhile
        check(org_id)


def waiting_ids(session: Session, deps: FlowDeps, *, org_id: str) -> list[uuid.UUID]:
    """The org's queue: every `new` message, oldest first, plus any whose claim is older than
    `deps.claim_lease` (left behind by a crashed run)."""
    query = (
        select(Message.id)
        .where(Message.org_id == org_id, _claimable(_now(), deps.claim_lease))
        .order_by(Message.received_at, Message.id)
    )
    return list(session.scalars(query))


def give_up(session: Session, message_id: uuid.UUID, *, org_id: str, actor: str, failures: int) -> bool:
    """Send a waiting message that keeps failing to a human. False if it is not `new` any more."""
    result = session.execute(
        update(Message)
        .where(Message.id == message_id, Message.org_id == org_id, Message.triage_status == NEW)
        .values(triage_status=NEEDS_HUMAN)
        .execution_options(synchronize_session="fetch")
    )
    if result.rowcount != 1:
        session.rollback()
        return False
    delete_steps(session, org_id, message_id)
    record(
        session,
        actor=actor,
        action="triage.needs_human",
        entity=f"message:{message_id}",
        payload={"reason": "failed repeatedly while other messages succeeded"},
        refs={
            "org_id": org_id,
            "message_id": message_id,
            "from_status": NEW,
            "to_status": NEEDS_HUMAN,
            "failures": failures,
        },
    )
    session.commit()
    return True


def triage_new(
    session: Session, deps: FlowDeps, *, org_id: str, limit: int | None = None
) -> list[TriageResult]:
    """Triage every `new` message of an org, oldest first, plus any whose claim is older than
    `deps.claim_lease` (left behind by a crashed run).

    A message whose run raises is reported as FAILED (its `triage.failed` audit row is already
    committed) and the loop moves on, so one message that always fails cannot block the rest.
    It stays `new` and is tried again on the next run; retries and fallback to a human are 1.11.

    Once a message is CAPPED, later ones are tried only if they are counted already; the rest are
    reported CAPPED without another attempt.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    _check_knowledge_base(session, deps, org_id)  # one clear error, not `failed=N`
    results: list[TriageResult] = []
    counted: set[uuid.UUID] | None = None  # set once the cap is reached
    for mid in waiting_ids(session, deps, org_id=org_id)[:limit]:
        if counted is not None and mid not in counted:
            results.append(TriageResult(mid, CAPPED))
            continue
        try:
            result = triage_message(session, mid, deps)
            if result.outcome == CAPPED:
                counted = counted_messages(session, org_id)
            results.append(result)
        except Exception:
            results.append(TriageResult(mid, FAILED))
    return results
