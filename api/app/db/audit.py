"""Audit trail writer. Every LLM call and state change goes through `record`."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.domain.ids import is_safe_ref
from app.domain.pii import mask, mask_obj

_REF_SCALARS = (str, int, float, bool, type(None))


def _check_ref(key: str, value: Any) -> None:
    items = value if isinstance(value, list | tuple) else [value]
    if not all(isinstance(v, _REF_SCALARS) for v in items):
        raise TypeError(f"audit ref {key!r} must be a scalar or a flat list of scalars")
    if not all(is_safe_ref(v) for v in items if isinstance(v, str)):
        # Don't echo the value: it may be PII.
        raise ValueError(f"audit ref {key!r} looks like PII; put free text in payload instead")


def record(
    session: Session,
    *,
    actor: str,
    action: str,
    entity: str,
    payload: dict[str, Any] | None = None,
    refs: dict[str, Any] | None = None,
    model: str | None = None,
    tokens: int | None = None,
    cost_usd: Decimal | float | None = None,
    latency_ms: int | None = None,
) -> AuditLog:
    """Add an audit row to the session. The caller owns the transaction.

    - `payload` is free text (prompts, outputs, error messages): every string in it is PII-masked.
    - `refs` are internal identifiers and counters (row ids, org id, counts, timestamps): stored
      unmasked, because masking would corrupt them (a UUID can look like a phone number). A ref
      string the PII masker would change is refused unless it is UUID-shaped. On a key clash,
      `refs` wins.
    - `entity` is an internal reference such as ``message:<uuid>`` and is stored as-is.
    - `actor` is masked, because it can be a person's email address.
    """
    refs = dict(refs or {})
    for key, value in refs.items():
        _check_ref(key, value)
        if isinstance(value, tuple):
            refs[key] = list(value)
    row = AuditLog(
        actor=mask(actor),
        action=action,
        entity=entity,
        payload={**mask_obj(payload or {}), **refs},
        model=model,
        tokens=tokens,
        cost_usd=Decimal(str(cost_usd)) if cost_usd is not None else None,
        latency_ms=latency_ms,
    )
    session.add(row)
    return row
