"""The public demo's bookkeeping: visitor sessions, usage limits and expiry (ADR 0015).

Expiry is the one place that deletes audit rows. It only ever does so for an org that
`create_session` made: `purge_org` refuses every other org.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, delete, func, or_, select, text
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import (
    AuditLog,
    Contact,
    ContactMemory,
    DemoSession,
    DemoUsage,
    Document,
    DraftRecord,
    Extraction,
    KbChunk,
    KbDocument,
    Message,
    MessageAttachment,
    Task,
    TriageStep,
)
from app.db.org import org_scope
from app.domain.demo import Limits, Refusal, Usage, refusal
from app.domain.ids import is_uuid

ACTOR = "system:demo"
# A request that began just before expiry may still be writing: wait this long before deleting.
PURGE_GRACE = timedelta(minutes=10)
# A purged visitor's session row is kept this long and swept again each time, so that rows written
# by a run that finished late are deleted too.
SESSION_RETENTION = timedelta(days=7)
_LOCK_KEY = 0x44454D4F  # one Postgres advisory lock for all reservations

# Children before parents. `entity` prefix of the audit rows each table's ids appear in.
_ORG_TABLES = (
    (TriageStep, None),
    (Extraction, "extraction"),
    (MessageAttachment, None),
    (DraftRecord, "draft"),
    (Document, "document"),
    (Task, "task"),
    (Message, "message"),
    (ContactMemory, "memory"),
    (Contact, "contact"),
    (KbChunk, None),
    (KbDocument, "kb_document"),
)


def lock(session: Session) -> None:
    """Take the demo's one lock until the transaction ends. Whoever counts against a cap and then
    writes must hold it across both, or requests arriving together can all pass the count."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})


class NotADemoOrg(ValueError):
    """Asked to delete an org that is not an expired demo session."""


def create_session(session: Session, *, now: datetime, ttl: timedelta) -> str:
    """A new visitor with its own org. The id is random and never taken from the request."""
    org_id = str(uuid.uuid4())
    with org_scope(session, org_id):
        session.add(DemoSession(org_id=org_id, created_at=now, expires_at=now + ttl))
        record(session, actor=ACTOR, action="demo.session", entity=f"org:{org_id}", refs={"org_id": org_id})
        session.commit()
    return org_id


def is_active(session: Session, org_id: str, *, now: datetime) -> bool:
    found = select(DemoSession.org_id).where(DemoSession.org_id == org_id, DemoSession.expires_at > now)
    return session.scalar(found) is not None


def reserve(session: Session, *, ip_hash: str, now: datetime, limits: Limits) -> uuid.UUID | Refusal:
    """Count one email against the limits, or say why not. Commits.

    The check and the insert happen under one lock, so visitors arriving together cannot both
    take the last place. The email keeps its place even if the run then fails."""
    lock(session)

    def used(since: timedelta, *where) -> tuple[int, int]:
        query = select(func.count(), func.coalesce(func.sum(DemoUsage.tokens), 0)).where(
            DemoUsage.created_at > now - since, *where
        )
        count, tokens = session.execute(query).one()
        return count, tokens

    day_emails, day_tokens = used(timedelta(days=1))
    usage = Usage(
        day_emails=day_emails,
        day_tokens=day_tokens,
        minute_tokens=used(timedelta(minutes=1))[1],
        visitor_hour_emails=used(timedelta(hours=1), DemoUsage.ip_hash == ip_hash)[0],
    )
    if why := refusal(usage, limits):
        session.rollback()
        return why
    row = DemoUsage(id=uuid.uuid4(), ip_hash=ip_hash, created_at=now, tokens=limits.reserve_tokens)
    session.add(row)
    # No visitor link: this row outlives the visitor.
    record(
        session,
        actor=ACTOR,
        action="demo.reserve",
        system=True,
        entity="demo:usage",
        refs={"usage_id": row.id, "tokens": row.tokens},
    )
    session.commit()
    return row.id


def settle(session: Session, usage_id: uuid.UUID, tokens: int) -> None:
    """Replace the reservation with the tokens the run really used. Commits."""
    if row := session.get(DemoUsage, usage_id):
        row.tokens = tokens
        record(
            session,
            actor=ACTOR,
            action="demo.settle",
            system=True,
            entity="demo:usage",
            refs={"usage_id": usage_id, "tokens": tokens},
        )
        session.commit()


def run_tokens(session: Session, message_id: uuid.UUID) -> int | None:
    """Tokens of the message's LLM calls, or None if any of them did not report usage."""
    calls = select(AuditLog.tokens).where(
        AuditLog.action == "llm.call", AuditLog.entity == f"message:{message_id}"
    )
    tokens = session.scalars(calls).all()
    return None if not tokens or None in tokens else sum(tokens)


def audit_of(session: Session, org_id: str) -> ColumnElement[bool]:
    """The audit rows of one org: those naming it, or one of its own objects."""
    entities = [f"org:{org_id}"]
    for model, kind in _ORG_TABLES:
        if kind:
            ids = session.scalars(select(model.id).where(model.org_id == org_id))
            entities += [f"{kind}:{i}" for i in ids]
    return or_(
        AuditLog.org_id == org_id,
        AuditLog.entity.in_(entities),
        AuditLog.payload["org_id"].as_string() == org_id,
    )


def purge_org(session: Session, org_id: str, *, now: datetime) -> dict[str, int]:
    """Delete everything of one expired visitor, audit rows included. The caller commits.

    Refuses any org that is not an expired `demo_sessions` row."""
    visitor = session.get(DemoSession, org_id) if is_uuid(org_id) else None
    if visitor is None or visitor.org_id != org_id:
        raise NotADemoOrg("not a demo visitor's org")
    expired = select(DemoSession.org_id).where(DemoSession.org_id == org_id, DemoSession.expires_at <= now)
    if session.scalar(expired) is None:
        raise NotADemoOrg("the demo session has not expired")

    # Collect the ids of the audit rows before the objects they name are gone.
    with org_scope(session, org_id):
        counts = {"audit_log": session.execute(delete(AuditLog).where(audit_of(session, org_id))).rowcount}
        for model, _ in _ORG_TABLES:
            deleted = session.execute(delete(model).where(model.org_id == org_id))
            counts[model.__tablename__] = deleted.rowcount
    return counts


def purge_expired(session: Session, *, now: datetime) -> int:
    """Delete the data of every visitor that expired over `PURGE_GRACE` ago, and day-old usage
    rows. Returns how many visitors had data. Commits once per visitor.

    Safe to run twice at once: a visitor being purged is locked, and the other run skips it. One
    visitor that fails is recorded and left for the next run."""
    cutoff = now - PURGE_GRACE
    org_ids = session.scalars(select(DemoSession.org_id).where(DemoSession.expires_at <= cutoff)).all()
    purged = 0
    for org_id in org_ids:
        try:
            purged += _purge_one(session, org_id, now=now)
        except Exception as exc:
            session.rollback()
            record(
                session,
                actor=ACTOR,
                action="demo.purge_failed",
                system=True,
                entity="demo:purge",
                refs={"error": type(exc).__name__},
            )
            session.commit()
    old = session.execute(delete(DemoUsage).where(DemoUsage.created_at <= now - timedelta(days=2))).rowcount
    if old:
        record(
            session,
            actor=ACTOR,
            action="demo.purge",
            entity="demo:purge",
            refs={"demo_usage": old},
            system=True,
        )
    session.commit()
    return purged


def _purge_one(session: Session, org_id: str, *, now: datetime) -> int:
    lock = select(DemoSession).where(DemoSession.org_id == org_id).with_for_update(skip_locked=True)
    visitor = session.scalar(lock)
    if visitor is None:
        session.rollback()
        return 0
    counts = purge_org(session, org_id, now=now)
    had_data = any(counts.values())
    if had_data:
        record(session, actor=ACTOR, action="demo.purge", entity="demo:purge", refs=counts, system=True)
    # SQLite gives back naive times.
    expired = visitor.expires_at.replace(tzinfo=visitor.expires_at.tzinfo or now.tzinfo)
    if expired <= now - SESSION_RETENTION:
        session.delete(visitor)
    session.commit()
    return int(had_data)
