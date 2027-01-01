"""Audit trail writer. Every LLM call and state change goes through `record`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.db.org import bound_org
from app.domain.ids import is_actor_ref, is_safe_ref
from app.domain.pii import LOG_TEXT_MAX, mask_for_log, mask_obj

RefScalar = str | int | float | bool | datetime | uuid.UUID | None
ACTOR_MAX = 200  # fits the 255-character column with the truncation marker
_REF_TYPES = (str, int, float, bool, datetime, uuid.UUID, type(None))
# The only actions that belong to no org (the demo's limits and expiry, ADR 0015).
SYSTEM_ACTIONS = frozenset({"demo.reserve", "demo.settle", "demo.purge", "demo.purge_failed"})


class AuditOrgError(ValueError):
    """The row's org is missing, contradicts the session's, or a system row is not one."""


def _serialize_ref_item(key: str, value: Any) -> Any:
    if isinstance(value, datetime):
        # UTC, ISO-8601, whole seconds; a naive datetime is taken as UTC.
        utc = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return utc.isoformat(timespec="seconds")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str) and not is_safe_ref(value):
        # Only plain strings are inspected. Don't echo the value: it may be PII.
        raise ValueError(f"audit ref {key!r} looks like PII; put free text in payload instead")
    return value


def _serialize_ref(key: str, value: Any) -> Any:
    items = list(value) if isinstance(value, list | tuple) else [value]
    if not all(isinstance(v, _REF_TYPES) for v in items):
        raise TypeError(f"audit ref {key!r} must be a scalar or a flat list of scalars")
    out = [_serialize_ref_item(key, v) for v in items]
    return out if isinstance(value, list | tuple) else out[0]


def record(
    session: Session,
    *,
    actor: str,
    action: str,
    entity: str,
    payload: dict[str, Any] | None = None,
    refs: dict[str, RefScalar | list[RefScalar] | tuple[RefScalar, ...]] | None = None,
    model: str | None = None,
    tokens: int | None = None,
    cost_usd: Decimal | float | None = None,
    latency_ms: int | None = None,
    system: bool = False,
    row_id: uuid.UUID | None = None,
) -> AuditLog:
    """Add an audit row to the session. The caller owns the transaction.

    The row's `org_id` is `refs["org_id"]`, else the org bound to the session (`db.org`); with
    neither, or if they differ, AuditOrgError. `system=True` writes no org, and is required for,
    and only allowed for, `SYSTEM_ACTIONS`.

    - `payload` is free text (prompts, outputs, error messages): every string in it is PII-masked.
    - `refs` are internal identifiers and counters, passed as typed values (UUID, datetime, int,
      ...) and serialized here: UUIDs as strings, datetimes as UTC ISO-8601 at whole seconds. They
      are stored unmasked, because masking would corrupt them (a UUID can look like a phone
      number). Only plain strings are PII-checked: one the masker would change is refused unless
      it is UUID-shaped. On a key clash, `refs` wins.
    - `entity` is an internal reference such as ``message:<uuid>`` and is stored as-is.
    - `actor` is masked, because it can be a person's email address. Only exactly `reviewer:<uuid>` is
      stored as it is: a UUID with no letter a-f looks like a phone number to the masker.
    - `row_id` sets the row's id, for a writer that must be able to tell whether it is stored.
    - Every free-text string (payload values and keys, actor) is cut to a bounded length before
      masking, so a huge input can neither slow `mask` down nor overflow a column (ADR 0007).
    """
    serialized_refs = {key: _serialize_ref(key, value) for key, value in (refs or {}).items()}
    org_id = _row_org(session, action, serialized_refs.get("org_id"), system)
    row = AuditLog(
        id=row_id or uuid.uuid4(),
        actor=actor if is_actor_ref(actor) else mask_for_log(actor, ACTOR_MAX),
        action=action,
        entity=entity,
        payload={**mask_obj(payload or {}, LOG_TEXT_MAX), **serialized_refs},
        org_id=org_id,
        model=model,
        tokens=tokens,
        cost_usd=Decimal(str(cost_usd)) if cost_usd is not None else None,
        latency_ms=latency_ms,
    )
    session.add(row)
    return row


def _row_org(session: Session, action: str, named: str | None, system: bool) -> str | None:
    if system != (action in SYSTEM_ACTIONS) or (system and named):
        raise AuditOrgError(f"audit action {action!r}: system=True is for system actions, with no org")
    if system:
        return None
    bound = bound_org(session)
    if named and bound and named != bound:
        raise AuditOrgError(f"audit action {action!r} names another org than the session's")
    if not (named or bound):
        raise AuditOrgError(f"audit action {action!r} has no org")
    return named or bound
