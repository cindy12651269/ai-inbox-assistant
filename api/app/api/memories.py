"""Contact memory API (task 1.8, ADR 0020): view, add, edit and delete what we remember.

Same signed-in reviewer and org scoping as the drafts API: another org's memory is 404. A
contact is named by its `contact_key`, never by address, and a new memory finds its contact from a
message of the org. Edits and deletes need the version the caller read; a stale one is 409. Not
mounted in the public demo.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ReviewerDep, SessionDep, TokenFirstRoute
from app.db.models import ContactMemory
from app.domain.memory import MAX_TEXT, MemoryRefused, MemorySource
from app.services import memory as svc

router = APIRouter(prefix="/memories", tags=["memories"], route_class=TokenFirstRoute)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MemoryIn(_In):
    message_id: uuid.UUID  # a message of this org from the contact the memory is about
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class MemoryPatch(_In):
    expected_version: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class MemoryOut(BaseModel):
    id: uuid.UUID
    contact_key: str
    text: str
    source: str  # message | review_edit | manual
    source_ref: uuid.UUID | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    version: int


def _out(m: ContactMemory) -> MemoryOut:
    return MemoryOut(
        id=m.id,
        contact_key=m.contact_key,
        text=m.text,
        source=m.source,
        source_ref=m.source_ref,
        created_by=m.created_by,
        created_at=m.created_at,
        updated_at=m.updated_at,
        version=m.version,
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
        raise HTTPException(409, "the memory changed since it was read; read it again") from exc
    except MemoryRefused as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[MemoryOut])
def list_memories(
    session: SessionDep,
    reviewer: ReviewerDep,
    contact_key: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[MemoryOut]:
    return [_out(m) for m in svc.list_memories(session, reviewer.org_id, contact=contact_key, limit=limit)]


@router.post("", response_model=MemoryOut, status_code=201)
def add_memory(req: MemoryIn, session: SessionDep, reviewer: ReviewerDep) -> MemoryOut:
    return _errors(
        session,
        lambda: _out(
            svc.create_memory(
                session,
                org_id=reviewer.org_id,
                message_id=req.message_id,
                text=req.text,
                source=MemorySource.MANUAL,
                actor=reviewer.actor,
            )
        ),
    )


@router.patch("/{memory_id}", response_model=MemoryOut)
def edit_memory(
    memory_id: uuid.UUID, req: MemoryPatch, session: SessionDep, reviewer: ReviewerDep
) -> MemoryOut:
    return _errors(
        session,
        lambda: _out(
            svc.update_memory(
                session,
                org_id=reviewer.org_id,
                memory_id=memory_id,
                expected_version=req.expected_version,
                text=req.text,
                actor=reviewer.actor,
            )
        ),
    )


@router.delete("/{memory_id}", status_code=204)
def delete_memory(
    memory_id: uuid.UUID,
    session: SessionDep,
    reviewer: ReviewerDep,
    expected_version: Annotated[int, Query(ge=1)],
) -> None:
    _errors(
        session,
        lambda: svc.delete_memory(
            session,
            org_id=reviewer.org_id,
            memory_id=memory_id,
            expected_version=expected_version,
            actor=reviewer.actor,
        ),
    )
