"""Whether a worker that sends queued replies is running for an org (#186, ADR 0035).

It leaves one row per org, overwritten at most once a minute. This is no state change of the product,
so it writes no audit row.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import SendWorker
from app.services.review import utc

BEAT_EVERY = timedelta(minutes=1)


def beat(session: Session, org_id: str, now: datetime) -> bool:
    """Say that a send worker is running. False: one said so less than a minute ago. Commits."""
    old = or_(SendWorker.seen_at <= now - BEAT_EVERY, SendWorker.seen_at > now)  # a clock set back too
    written = session.execute(
        update(SendWorker).where(SendWorker.org_id == org_id, old).values(seen_at=now)
    ).rowcount
    if not written and last_seen(session, org_id) is None:
        try:
            with session.begin_nested():
                session.add(SendWorker(org_id=org_id, seen_at=now))
            written = 1
        except IntegrityError:  # another worker was first
            pass
    session.commit()
    return bool(written)


def last_seen(session: Session, org_id: str) -> datetime | None:
    return utc(session.scalar(select(SendWorker.seen_at).where(SendWorker.org_id == org_id)))
