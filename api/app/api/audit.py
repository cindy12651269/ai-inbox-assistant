"""The org's audit trail (task 2.1). Read only; not mounted in the public demo.

Only rows of the reviewer's org: a system row, which has no org, is never listed. The payload is
cut down to an allow-list (`domain.audit_view`).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import ReviewerDep, SessionDep
from app.api.paging import MAX_PAGE, before, encode_cursor
from app.db.models import AuditLog
from app.domain.audit_view import details
from app.services.review import utc

router = APIRouter(prefix="/audit", tags=["audit"])


class AuditRow(BaseModel):
    id: uuid.UUID
    created_at: datetime
    actor: str
    action: str
    entity: str
    model: str | None
    tokens: int | None
    cost_usd: float | None
    latency_ms: int | None
    details: dict[str, Any]


class AuditPage(BaseModel):
    items: list[AuditRow]
    next_cursor: str | None


@router.get("", response_model=AuditPage)
def list_audit(
    session: SessionDep,
    reviewer: ReviewerDep,
    action: Annotated[str | None, Query(max_length=64)] = None,
    entity: Annotated[str | None, Query(max_length=255)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    cursor: str | None = None,
) -> AuditPage:
    """Newest first, keyset-paginated on (created_at, id). `action` and `entity` match exactly."""
    query = select(AuditLog).where(AuditLog.org_id == reviewer.org_id)
    if action is not None:
        query = query.where(AuditLog.action == action)
    if entity is not None:
        query = query.where(AuditLog.entity == entity)
    if cursor:
        query = query.where(before(AuditLog.created_at, AuditLog.id, cursor))
    rows = session.scalars(
        query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)
    ).all()
    last = rows[limit - 1] if len(rows) > limit else None
    return AuditPage(
        items=[
            AuditRow(
                id=r.id,
                created_at=utc(r.created_at),
                actor=r.actor,
                action=r.action,
                entity=r.entity,
                model=r.model,
                tokens=r.tokens,
                cost_usd=r.cost_usd,
                latency_ms=r.latency_ms,
                details=details(r.action, r.payload),
            )
            for r in rows[:limit]
        ],
        next_cursor=encode_cursor(last.created_at, last.id) if last else None,
    )
