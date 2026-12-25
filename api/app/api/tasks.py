"""Tasks API (task 1.9, ADR 0022): list, add and change tasks.

Same signed-in reviewer and org scoping as the other review endpoints: another org's task is
404. A change needs the version the caller read; a stale one is 409. There is no delete. Not
mounted in the public demo.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import NotifierDep, ReviewerDep, SessionDep, SettingsDep, TokenFirstRoute
from app.db.models import Task
from app.domain.tasks import MAX_TITLE, TaskKind, TaskRefused, TaskStatus
from app.domain.triage import UrgencyLevel
from app.services import tasks as svc
from app.services.notify import notify_task

router = APIRouter(prefix="/tasks", tags=["tasks"], route_class=TokenFirstRoute)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskIn(_In):
    # Only what a person adds by hand; the urgent marker is made by the flow.
    kind: TaskKind = TaskKind.TODO
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    urgency: UrgencyLevel = UrgencyLevel.NORMAL
    message_id: uuid.UUID | None = None


class TaskPatch(_In):
    expected_version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=MAX_TITLE)
    status: TaskStatus | None = None


class TaskOut(BaseModel):
    id: uuid.UUID
    kind: str
    status: str
    title: str
    urgency: str
    message_id: uuid.UUID | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    version: int


def _out(t: Task) -> TaskOut:
    return TaskOut(
        id=t.id,
        kind=t.kind,
        status=t.status,
        title=t.title,
        urgency=t.urgency,
        message_id=t.message_id,
        created_by=t.created_by,
        created_at=t.created_at,
        updated_at=t.updated_at,
        version=t.version,
    )


def _errors(session, fn):
    """Map service errors to status codes. Nothing is committed on a failure."""
    try:
        result = fn()
        session.commit()
        return result
    except LookupError as exc:
        session.rollback()
        raise HTTPException(404, "not found") from exc
    except svc.VersionConflict as exc:
        session.rollback()
        raise HTTPException(409, "the task changed since it was read; read it again") from exc
    except TaskRefused as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[TaskOut])
def list_tasks(
    session: SessionDep,
    reviewer: ReviewerDep,
    status: TaskStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[TaskOut]:
    return [_out(t) for t in svc.list_tasks(session, reviewer.org_id, status=status, limit=limit)]


@router.get("/{task_id}", response_model=TaskOut)
def read_task(task_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> TaskOut:
    return _errors(session, lambda: _out(svc.get_task(session, reviewer.org_id, task_id)))


@router.post("", response_model=TaskOut, status_code=201)
def add_task(
    req: TaskIn, session: SessionDep, reviewer: ReviewerDep, notifier: NotifierDep, settings: SettingsDep
) -> TaskOut:
    if req.kind is TaskKind.URGENT:
        raise HTTPException(422, "urgent tasks are made by the triage flow")
    task = _errors(
        session,
        lambda: svc.create_task(
            session,
            org_id=reviewer.org_id,
            kind=req.kind,
            title=req.title,
            urgency=req.urgency,
            message_id=req.message_id,
            actor=reviewer.actor,
        )[0],
    )
    out = _out(task)
    # After the commit; never raises, so a Slack failure cannot fail the request.
    notify_task(session, notifier, task, link_base=settings.app_base_url)
    return out


@router.patch("/{task_id}", response_model=TaskOut)
def edit_task(task_id: uuid.UUID, req: TaskPatch, session: SessionDep, reviewer: ReviewerDep) -> TaskOut:
    return _errors(
        session,
        lambda: _out(
            svc.update_task(
                session,
                org_id=reviewer.org_id,
                task_id=task_id,
                expected_version=req.expected_version,
                title=req.title,
                status=req.status,
                actor=reviewer.actor,
            )
        ),
    )
