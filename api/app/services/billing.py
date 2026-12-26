"""Counting messages against an org's monthly cap (task 2.3, ADR 0027)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models import Org, Subscription, Usage
from app.domain.billing import cap_for, has_room, period_of

# The first key of a two-key advisory lock: not the knowledge base's, nor the demo's one-key lock.
_LOCK_CLASS = 0x5553


@dataclass(frozen=True)
class OverCap:
    used: int
    cap: int


def _lock_org(session: Session, org_id: str) -> None:
    """Until the transaction ends, so that two messages cannot both take the last place."""
    if session.get_bind().dialect.name == "postgresql":
        statement = text("SELECT pg_advisory_xact_lock(:class, hashtext(:org))")
        session.execute(statement, {"class": _LOCK_CLASS, "org": org_id})


def count_message(session: Session, org_id: str, message_id: uuid.UUID, at: datetime) -> OverCap | None:
    """None if the message may be processed: counted now, counted before, or the org is not
    metered. Only an org with a row in `orgs` is metered; demo visitors have none. The session is
    bound to the org, the caller has claimed the message in this transaction, and it commits, or
    rolls back on OverCap."""
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        return None
    counted = select(Usage.id).where(Usage.org_id == org_id, Usage.message_id == message_id)
    if session.scalar(counted) is not None:
        return None
    _lock_org(session, org_id)
    period = period_of(at)
    used = session.scalar(
        select(func.count()).select_from(Usage).where(Usage.org_id == org_id, Usage.period == period)
    )
    status = session.scalar(select(Subscription.status).where(Subscription.org_id == org_id))
    cap = cap_for(status)
    if not has_room(used, cap):
        return OverCap(used, cap)
    session.add(Usage(org_id=org_id, message_id=message_id, period=period))
    session.flush()
    return None


def counted_messages(session: Session, org_id: str) -> set[uuid.UUID]:
    """The messages of the org that are counted already, and so may run again at the cap."""
    return set(session.scalars(select(Usage.message_id).where(Usage.org_id == org_id)))
