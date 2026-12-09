"""Fetch new mail from a provider, store it with dedup, and audit every fetch."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message
from app.domain.ids import is_safe_ref, is_valid_org_id
from app.domain.mail import InboundMessage, MailProvider
from app.domain.pii import mask

# Identifier columns are never truncated: a cut id could merge two different messages or threads.
_ID_FIELDS = ("provider_id", "thread_id")
# Optional header ids: kept whole if they fit, else dropped (None), never truncated.
_OPTIONAL_ID_FIELDS = ("rfc_message_id",)
# Free-text String columns copied from InboundMessage, truncated to the model's column limit.
_TEXT_FIELDS = ("sender", "subject")
# Rejected ids go into the audit row so the message can be found; keep each one short.
REJECTED_ID_MAX = 64


@dataclass(frozen=True)
class IngestResult:
    fetched: int
    stored: int
    duplicates: int
    rejected: int
    message_ids: tuple[str, ...]
    rejected_provider_ids: tuple[str, ...] = ()


def column_limit(field: str) -> int | None:
    """Max length of a String column on `messages`, read from the model (None for Text)."""
    col_type = Message.__table__.c[field].type
    return col_type.length if isinstance(col_type, String) else None


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _clean(value: str, limit: int | None) -> str:
    value = value.replace("\x00", "")  # Postgres text cannot hold NUL
    return value[:limit] if limit is not None else value


def _message_id_header(value: str | None) -> str | None:
    """Keep a Message-ID only if it fits whole: a cut id would thread the reply wrongly."""
    if not value or "\x00" in value or len(value) > (column_limit("rfc_message_id") or 0):
        return None
    return value


def _ids_fit(m: InboundMessage) -> bool:
    return all(
        "\x00" not in getattr(m, f) and len(getattr(m, f)) <= (column_limit(f) or 0) for f in _ID_FIELDS
    )


def _to_row(org_id: str, provider: str, m: InboundMessage) -> Message:
    text = {f: _clean(getattr(m, f), column_limit(f)) for f in _TEXT_FIELDS}
    return Message(
        org_id=org_id,
        provider=provider,
        provider_id=m.provider_id,
        thread_id=m.thread_id,
        body=_clean(m.body, None),
        received_at=_utc(m.received_at),
        source="email",
        rfc_message_id=_message_id_header(m.rfc_message_id),
        **text,
    )


def _rejected_ref(provider_id: object) -> str:
    """A short, PII-masked, NUL-free form of a rejected id for the audit row."""
    ref = mask(_clean(str(provider_id), REJECTED_ID_MAX))
    return ref if is_safe_ref(ref) else "<redacted>"  # never let the audit write itself fail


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

    Commits the session. If fetching or storing fails, nothing from the batch is kept, a
    `mail.fetch_failed` audit row (with the failing stage) is committed, and the error is re-raised.
    Messages whose ids don't fit their columns are skipped and listed as `rejected_provider_ids`.

    Raises ValueError for an `org_id` that is not a slug or UUID, before anything is fetched or
    written: org ids are stored unmasked in the audit trail, so they must not carry PII.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    entity = f"provider:{provider.name}"
    started = time.monotonic()
    base_refs = {"org_id": org_id, "since": since}

    def elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    stage = "fetch"
    try:
        inbound = provider.fetch_new(since)
        stage = "store"
        stored: list[Message] = []
        rejected: list[str] = []
        seen = _existing_ids(session, org_id, provider.name, [m.provider_id for m in inbound])
        for m in inbound:
            if not _ids_fit(m):
                rejected.append(_rejected_ref(m.provider_id))
                continue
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
                # A duplicate only if the row now exists; any other constraint failure is a real error.
                if m.provider_id not in _existing_ids(session, org_id, provider.name, [m.provider_id]):
                    raise
                continue
            stored.append(row)
    except Exception as exc:
        cleanup = "rollback"
        try:
            # Inside the protected block: a failing rollback (e.g. connection lost) must not
            # replace the original error either, and the audit write is still not attempted
            # on a session in an unknown state.
            session.rollback()
            cleanup = "audit write of mail.fetch_failed"
            record(
                session,
                actor=actor,
                action="mail.fetch_failed",
                entity=entity,
                refs={**base_refs, "stage": stage, "error": type(exc).__name__},
                latency_ms=elapsed_ms(),
            )
            session.commit()
        except Exception as cleanup_exc:
            # Never hide the original error behind the cleanup failure: re-raise it, with the
            # cleanup error attached as its cause and in a note.
            exc.add_note(f"{cleanup} after the error also failed: {type(cleanup_exc).__name__}")
            if cleanup != "rollback":
                try:
                    session.rollback()
                except Exception as rollback_exc:
                    exc.add_note(f"rollback after that also failed: {type(rollback_exc).__name__}")
            raise exc from cleanup_exc
        raise

    result = IngestResult(
        fetched=len(inbound),
        stored=len(stored),
        duplicates=len(inbound) - len(stored) - len(rejected),
        rejected=len(rejected),
        message_ids=tuple(str(r.id) for r in stored),
        rejected_provider_ids=tuple(rejected),
    )
    record(
        session,
        actor=actor,
        action="mail.fetch",
        entity=entity,
        refs={
            **base_refs,
            "fetched": result.fetched,
            "stored": result.stored,
            "duplicates": result.duplicates,
            "rejected": result.rejected,
            "message_ids": [r.id for r in stored],
            "rejected_provider_ids": list(result.rejected_provider_ids),
        },
        latency_ms=elapsed_ms(),
    )
    # Not in the try block on purpose. The audit row and the messages commit together, so a
    # failed commit loses both and never leaves stored mail without its audit row. A fallback
    # `mail.fetch_failed` write here would most likely fail the same way (connection lost,
    # database down), so the error propagates to the caller and the next run retries the window.
    session.commit()
    return result
