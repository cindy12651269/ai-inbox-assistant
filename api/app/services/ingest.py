"""Fetch new mail from a provider, store it with dedup, and audit every fetch."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message
from app.domain.mail import InboundMessage, MailProvider


@dataclass(frozen=True)
class IngestResult:
    fetched: int
    stored: int
    duplicates: int
    message_ids: tuple[str, ...]


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _to_row(org_id: str, provider: str, m: InboundMessage) -> Message:
    return Message(
        org_id=org_id,
        provider=provider,
        provider_id=m.provider_id,
        thread_id=m.thread_id,
        sender=m.sender,
        subject=m.subject,
        body=m.body,
        received_at=_utc(m.received_at),
        source="email",
    )


def _existing_ids(session: Session, org_id: str, provider: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    query = select(Message.provider_id).where(
        Message.org_id == org_id,
        Message.provider == provider,
        Message.provider_id.in_(set(ids)),
    )
    return set(session.scalars(query))


def fetch_and_store(
    session: Session,
    provider: MailProvider,
    *,
    org_id: str,
    since: datetime,
    actor: str = "system",
) -> IngestResult:
    """Fetch messages newer than `since`, insert the ones not stored yet, and write one audit row.

    Commits the session: the audit row must persist even when the provider fails, in which case a
    `mail.fetch_failed` row is committed and the error is re-raised.
    """
    entity = f"provider:{provider.name}"
    started = time.monotonic()
    try:
        inbound = provider.fetch_new(since)
    except Exception as exc:
        session.rollback()
        record(
            session,
            actor=actor,
            action="mail.fetch_failed",
            entity=entity,
            payload={"org_id": org_id, "since": _utc(since).isoformat(), "error": type(exc).__name__},
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        session.commit()
        raise

    stored: list[Message] = []
    seen = _existing_ids(session, org_id, provider.name, [m.provider_id for m in inbound])
    for m in inbound:
        if m.provider_id in seen:
            continue
        seen.add(m.provider_id)
        row = _to_row(org_id, provider.name, m)
        try:
            # Savepoint per row: a concurrent insert of the same id only skips that row.
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError:
            continue
        stored.append(row)

    result = IngestResult(
        fetched=len(inbound),
        stored=len(stored),
        duplicates=len(inbound) - len(stored),
        message_ids=tuple(str(r.id) for r in stored),
    )
    record(
        session,
        actor=actor,
        action="mail.fetch",
        entity=entity,
        payload={
            "org_id": org_id,
            "since": _utc(since).isoformat(),
            "fetched": result.fetched,
            "stored": result.stored,
            "duplicates": result.duplicates,
            "message_ids": list(result.message_ids),
        },
        latency_ms=int((time.monotonic() - started) * 1000),
    )
    session.commit()
    return result
