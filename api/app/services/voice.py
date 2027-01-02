"""Runs the voice agent's tools and records a call's end (task 3.1, ADR 0049).

The tools reach the knowledge base search and the task service, and nothing else: no message, contact,
draft, memory or existing task is read, and nothing is sent, approved or deleted. The org is the
settings'. `tests/test_architecture.py` holds this file to that.

Each tool call is decided once. Its audit rows have ids made from the call's and the tool call's ids, so
a repeated or replayed request finds them, and the limits are counted from them: no table is needed.

- `voice.tool_started` is committed before the tool runs, and `voice.tool_call` holds the outcome.
- A repeat gets the first outcome's sentence, and no search is run and no task made for it.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import AuditLog, Task
from app.domain import voice
from app.domain.tasks import TaskKind, TaskRefused
from app.domain.triage import UrgencyLevel
from app.domain.voice import Answer, CallEnded, Outcome, Tool, ToolCall, ToolRequest
from app.retrieval.base import KnowledgeBase, ModelCall
from app.send.deadline import DeadlineExceeded, call_with_deadline
from app.services.kb import audit_query
from app.services.tasks import create_task

log = logging.getLogger(__name__)
ACTOR = "system:voice"
STARTED, RESULT, ENDED = "voice.tool_started", "voice.tool_call", "voice.call_ended"
# The first key of a two-key advisory lock, unlike the other services'.
_LOCK_CLASS = 0x564F


@dataclass
class Handled:
    answers: list[Answer] = field(default_factory=list)
    new_tasks: list[uuid.UUID] = field(default_factory=list)  # to notify the team about


@dataclass(frozen=True)
class _Run:
    """One tool call on its way: our ids, and the platform's id of the call for the callback's title."""

    org_id: str
    call: uuid.UUID
    id: uuid.UUID
    call_ref: str
    tool: Tool | None

    @property
    def refs(self) -> dict[str, object]:
        return {
            "org_id": self.org_id,
            "call_id": self.call,
            "tool_call_id": self.id,
            "tool": self.tool.value if self.tool else "unknown",  # never a name we do not know
        }


def _lock_org(session: Session, org_id: str) -> None:
    """Until the transaction ends: an org's tool calls are admitted one after the other."""
    if session.get_bind().dialect.name == "postgresql":
        statement = text("SELECT pg_advisory_xact_lock(:class, hashtext(:org))")
        session.execute(statement, {"class": _LOCK_CLASS, "org": org_id})


def _count(session: Session, model, *where) -> int:
    return session.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _over_the_limit(session: Session, run: _Run, now: datetime) -> bool:
    mine = (AuditLog.org_id == run.org_id, AuditLog.action == STARTED)
    return (
        _count(session, AuditLog, *mine, AuditLog.entity == f"voice_call:{run.call}") >= voice.MAX_TOOL_CALLS
        or _count(session, AuditLog, *mine, AuditLog.created_at > now - voice.MINUTE) >= voice.MAX_PER_MINUTE
    )


def _task_limit(session: Session, run: _Run, now: datetime) -> bool:
    mine = (Task.org_id == run.org_id, Task.created_by == ACTOR)
    if _count(session, Task, *mine, Task.created_at > now - voice.HOUR) >= voice.MAX_TASKS_PER_HOUR:
        return True
    of_call = Task.dedupe_key.startswith(f"voice:{run.call}:") & (
        Task.dedupe_key != voice.handoff_key(run.call)
    )
    return run.tool is Tool.TASK and _count(session, Task, *mine, of_call) >= voice.MAX_TASKS


def _finish(session: Session, run: _Run, outcome: Outcome, started: float, **refs) -> None:
    record(
        session,
        actor=ACTOR,
        action=RESULT,
        entity=f"voice_call:{run.call}",
        refs={**run.refs, "outcome": outcome.value, **refs},
        latency_ms=int((time.monotonic() - started) * 1000),
        row_id=voice.result_id(run.id),
    )
    session.commit()


def _repeated(session: Session, run: _Run) -> Answer | None:
    """The answer of a tool call that was made before, as far as it may be given again."""
    result = session.get(AuditLog, voice.result_id(run.id))
    if result is None and session.get(AuditLog, run.id) is None:
        return None
    log.warning("voice tool call repeated")
    outcome = Outcome(result.payload["outcome"]) if result else Outcome.UNAVAILABLE
    if outcome is Outcome.FOUND:
        return Answer("", voice.REPEATED_SEARCH, ok=False)
    return Answer("", voice.sentence(run.tool, outcome), outcome in voice.GOOD)


def run_tools(
    session: Session,
    request: ToolRequest,
    *,
    org_id: str,
    platform: str,
    knowledge: KnowledgeBase,
    clock: Callable[[], datetime],
) -> Handled:
    """The session is bound to `org_id`, which comes from the server's settings. Commits. Never raises
    for one tool call: the agent gets a fixed sentence, and the log the kind of error."""
    handled = Handled()
    call, deadline = voice.call_id(org_id, platform, request.call_ref), time.monotonic() + voice.BUDGET_S
    for asked in request.calls:
        tool = Tool(asked.name) if asked.name in tuple(Tool) else None
        run = _Run(org_id, call, voice.tool_call_id(call, asked.ref), request.call_ref, tool)
        started = time.monotonic()
        try:
            reply = _run(session, run, asked, knowledge, clock(), started, deadline, handled.new_tasks)
        except Exception as exc:
            session.rollback()
            log.error("voice tool call failed: %s", type(exc).__name__)
            reply = _failed(session, run, started)
        handled.answers.append(Answer(asked.ref, reply.text, reply.ok))
    return handled


def _failed(session: Session, run: _Run, started: float) -> Answer:
    try:
        # Another request may have finished the same tool call meanwhile; then that one counts.
        if (before := session.get(AuditLog, voice.result_id(run.id))) is None:
            _finish(session, run, Outcome.UNAVAILABLE, started)
        elif (outcome := Outcome(before.payload["outcome"])) in voice.GOOD - {Outcome.FOUND}:
            return Answer("", voice.sentence(run.tool, outcome), ok=True)
    except Exception as exc:
        session.rollback()
        log.error("voice tool call not recorded: %s", type(exc).__name__)
    return Answer("", voice.sentence(run.tool, Outcome.UNAVAILABLE), ok=False)


def _run(
    session: Session,
    run: _Run,
    asked: ToolCall,
    knowledge: KnowledgeBase,
    now: datetime,
    started: float,
    deadline: float,
    new_tasks: list[uuid.UUID],
) -> Answer:
    def done(outcome: Outcome, words: str | None = None, **refs) -> Answer:
        _finish(session, run, outcome, started, **refs)
        return Answer("", words or voice.sentence(run.tool, outcome), outcome in voice.GOOD)

    _lock_org(session, run.org_id)
    if (again := _repeated(session, run)) is not None:
        session.rollback()
        return again
    if _over_the_limit(session, run, now):
        return done(Outcome.LIMITED)
    record(
        session,
        actor=ACTOR,
        action=STARTED,
        entity=f"voice_call:{run.call}",
        refs=run.refs,
        row_id=run.id,
    )
    read = voice.read_tool(asked)
    if isinstance(read, Outcome):
        return done(read)
    tool, args = read
    if tool is Tool.SEARCH:
        session.commit()  # no transaction is open during the model call
        outcome, words = _search(session, run, args.question, knowledge, deadline)
        return done(outcome, words)

    if _task_limit(session, run, now):
        return done(Outcome.LIMITED)
    handoff = tool is Tool.HANDOFF
    try:
        task, created = create_task(
            session,
            org_id=run.org_id,
            kind=TaskKind.CALLBACK if handoff else TaskKind.TODO,
            title=voice.callback_title(args.reason, run.call_ref)
            if handoff
            else voice.task_title(args.title),
            urgency=UrgencyLevel.URGENT if handoff else UrgencyLevel.NORMAL,
            dedupe_key=voice.handoff_key(run.call) if handoff else voice.task_key(run.call, run.id),
            actor=ACTOR,
        )
    except TaskRefused:
        return done(Outcome.INVALID)
    task_id = task.id
    reply = done(Outcome.CREATED if created else Outcome.EXISTS, task_id=task_id)
    if created:
        new_tasks.append(task_id)
    return reply


def _search(
    session: Session, run: _Run, question: str, knowledge: KnowledgeBase, deadline: float
) -> tuple[Outcome, str | None]:
    """The drafts' own search, within what is left of the request's time."""
    calls: list[ModelCall] = []
    left = deadline - time.monotonic()
    if left <= 0:
        return Outcome.TIMEOUT, None
    try:
        found = call_with_deadline(
            lambda: knowledge.search(run.org_id, question, voice.MAX_PASSAGES, on_call=calls.append),
            left,
            f"voice:{run.id}",
        )
        outcome = Outcome.FOUND if found else Outcome.NOT_FOUND
    except DeadlineExceeded:
        # It may still be running, and its own report would come too late to be stored.
        if not calls:
            calls.append(ModelCall("unknown", int(left * 1000), error="DeadlineExceeded"))
        found, outcome = [], Outcome.TIMEOUT
    except Exception as exc:
        log.error("voice search failed: %s", type(exc).__name__)
        found, outcome = [], Outcome.UNAVAILABLE
    for call in list(calls):
        audit_query(session, org_id=run.org_id, actor=ACTOR, call=call)
    return outcome, voice.passages_text([p.text for p in found]) if found else None


def end_call(session: Session, ended: CallEnded, *, org_id: str, platform: str) -> bool:
    """Record a call's end once; False for a repeat. #37 stores the transcript and its summary here, in
    this transaction."""
    call = voice.call_id(org_id, platform, ended.call_ref)
    _lock_org(session, org_id)
    if session.get(AuditLog, voice.ended_id(call)) is not None:
        session.rollback()
        return False
    record(
        session,
        actor=ACTOR,
        action=ENDED,
        entity=f"voice_call:{call}",
        refs={
            "org_id": org_id,
            "call_id": call,
            "outcome": ended.ended_by.value,
            "seconds": ended.seconds,
            "cost_known": ended.cost_usd is not None,
        },
        cost_usd=ended.cost_usd,
        row_id=voice.ended_id(call),
    )
    session.commit()
    return True


def tasks_of(session: Session, org_id: str, ids: Sequence[uuid.UUID]) -> list[Task]:
    return list(session.scalars(select(Task).where(Task.org_id == org_id, Task.id.in_(ids)))) if ids else []
