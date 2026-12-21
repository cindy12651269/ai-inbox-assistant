"""Tasks: create, list and change (task 1.9, ADR 0022).

Every function takes the org and filters on it: another org's task is "not found". A change needs
the version the caller read and raises `VersionConflict` if it moved (HTTP 409). Audit rows hold
ids, kind, urgency, status and field names, never the title. The functions flush but do not commit.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message, Task
from app.domain.tasks import TaskKind, TaskRefused, TaskStatus, clean_title, urgent_dedupe_key
from app.domain.triage import UrgencyLevel


class VersionConflict(RuntimeError):
    """The task changed since the caller read it."""


def _audit(session: Session, action: str, task: Task, actor: str, **extra) -> None:
    record(
        session,
        actor=actor,
        action=action,
        entity=f"task:{task.id}",
        refs={
            "org_id": task.org_id,
            "task_id": task.id,
            "message_id": task.message_id,
            "kind": task.kind,
            "urgency": task.urgency,
            "status": task.status,
            **extra,
        },
    )


def create_task(
    session: Session,
    *,
    org_id: str,
    kind: TaskKind,
    title: str,
    urgency: UrgencyLevel = UrgencyLevel.NORMAL,
    message_id: uuid.UUID | None = None,
    dedupe_key: str | None = None,
    actor: str,
) -> tuple[Task, bool]:
    """Add a task and return (task, created). With a `dedupe_key` that already exists in the org,
    nothing is written and the existing task comes back with created=False.

    LookupError if `message_id` is not a message of this org; TaskRefused if the title is invalid.
    """
    stored = clean_title(title)
    if message_id is not None and (
        session.scalar(select(Message.id).where(Message.id == message_id, Message.org_id == org_id)) is None
    ):
        raise LookupError("message not found")
    if dedupe_key is not None:
        existing = session.scalar(select(Task).where(Task.org_id == org_id, Task.dedupe_key == dedupe_key))
        if existing is not None:
            return existing, False
    now = datetime.now(UTC)
    task = Task(
        org_id=org_id,
        message_id=message_id,
        kind=kind.value,
        status=TaskStatus.OPEN.value,
        title=stored,
        urgency=urgency.value,
        dedupe_key=dedupe_key,
        created_by=actor,
        created_at=now,
        updated_at=now,
    )
    session.add(task)
    session.flush()
    _audit(session, "task.create", task, actor, title_length=len(stored))
    return task, True


def create_urgent_task(
    session: Session, *, org_id: str, message_id: uuid.UUID, actor: str
) -> tuple[Task, bool]:
    """The urgent marker of a message: one per message, however often the flow reruns. Its title is
    fixed text: a subject or any other part of the message is never copied."""
    return create_task(
        session,
        org_id=org_id,
        kind=TaskKind.URGENT,
        title="Urgent message to review",
        urgency=UrgencyLevel.URGENT,
        message_id=message_id,
        dedupe_key=urgent_dedupe_key(message_id),
        actor=actor,
    )


def list_tasks(
    session: Session, org_id: str, *, status: TaskStatus | None = None, limit: int = 100
) -> list[Task]:
    query = select(Task).where(Task.org_id == org_id)
    if status is not None:
        query = query.where(Task.status == status.value)
    return list(session.scalars(query.order_by(Task.created_at.desc(), Task.id).limit(limit)))


def get_task(session: Session, org_id: str, task_id: uuid.UUID) -> Task:
    task = session.scalar(select(Task).where(Task.id == task_id, Task.org_id == org_id))
    if task is None:
        raise LookupError("task not found")
    return task


def update_task(
    session: Session,
    *,
    org_id: str,
    task_id: uuid.UUID,
    expected_version: int,
    actor: str,
    title: str | None = None,
    status: TaskStatus | None = None,
) -> Task:
    """Change the title and/or status. LookupError if absent or another org's; TaskRefused if
    nothing changes or the title is invalid; VersionConflict if the version moved."""
    task = get_task(session, org_id, task_id)
    values: dict[str, object] = {}
    if title is not None:
        values["title"] = clean_title(title)
    if status is not None:
        values["status"] = status.value
    if not values:
        raise TaskRefused("nothing to change")
    old_status = task.status
    won = session.execute(
        update(Task)
        .where(Task.id == task_id, Task.org_id == org_id, Task.version == expected_version)
        .values(**values, updated_at=datetime.now(UTC), version=Task.version + 1)
    ).rowcount
    if won != 1:
        raise VersionConflict("the task changed since it was read")
    session.refresh(task)
    _audit(
        session,
        "task.update",
        task,
        actor,
        changed=sorted(values),
        from_status=old_status,
        version=task.version,
    )
    return task
