"""Audit trail writer. Every LLM call and state change goes through `record`."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.domain.pii import mask, mask_obj


def record(
    session: Session,
    *,
    actor: str,
    action: str,
    entity: str,
    payload: dict[str, Any] | None = None,
    model: str | None = None,
    tokens: int | None = None,
    cost_usd: Decimal | float | None = None,
    latency_ms: int | None = None,
) -> AuditLog:
    """Add an audit row (PII masked) to the session. The caller owns the transaction."""
    row = AuditLog(
        actor=mask(actor),
        action=action,
        entity=mask(entity),
        payload=mask_obj(payload or {}),
        model=model,
        tokens=tokens,
        cost_usd=Decimal(str(cost_usd)) if cost_usd is not None else None,
        latency_ms=latency_ms,
    )
    session.add(row)
    return row
