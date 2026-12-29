"""Read an org's model usage from the audit log (task 2.4, ADR 0028). Added up in SQL: no row and no
payload text leaves the database."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import String, case, func, literal_column, select
from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.domain.usage import Group

KINDS = {"llm.call": "llm", "embedding.call": "embedding"}


def _day(session: Session):
    """The UTC date of a row, as "YYYY-MM-DD"."""
    if session.get_bind().dialect.name == "postgresql":
        utc = func.timezone(literal_column("'UTC'"), AuditLog.created_at)
        return func.to_char(utc, literal_column("'YYYY-MM-DD'"))
    # SQLite stores UTC text. Not strftime: some versions round the last microsecond into the next day.
    return func.substr(AuditLog.created_at, 1, 10, type_=String)


def call_groups(session: Session, org_id: str, start: datetime, end: datetime) -> list[Group]:
    """The org's model calls in [start, end), added up per UTC day, model and kind."""
    day = _day(session).label("day")
    failed = case((AuditLog.payload["valid"].as_boolean().is_(False), 1), else_=0)
    query = (
        select(
            day,
            AuditLog.model,
            AuditLog.action,
            func.count(),
            func.sum(failed),
            func.sum(AuditLog.tokens),
            func.count() - func.count(AuditLog.tokens),
            func.sum(AuditLog.cost_usd),
            func.count() - func.count(AuditLog.cost_usd),
            func.max(AuditLog.cost_usd),
        )
        .where(
            AuditLog.org_id == org_id,
            AuditLog.action.in_(KINDS),
            AuditLog.created_at >= start,
            AuditLog.created_at < end,
        )
        .group_by(day, AuditLog.model, AuditLog.action)
    )
    return [
        Group(d, model or "unknown", KINDS[action], calls, bad, tokens, no_tokens, cost, no_cost, top)
        for d, model, action, calls, bad, tokens, no_tokens, cost, no_cost, top in session.execute(query)
    ]
