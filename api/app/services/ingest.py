"""Fetch new mail from a provider, store it and its attachments with dedup, and audit every fetch."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message, MessageAttachment
from app.domain.ids import is_safe_ref, is_valid_org_id
from app.domain.mail import InboundMessage, MailProvider
from app.domain.mailbox import require_mailbox, stored_values
from app.domain.pii import mask
from app.services.documents import Downloaded, download, store_documents

# Identifier columns are never truncated: a cut id could merge two different messages or threads.
_ID_FIELDS = ("provider_id", "thread_id")
# Optional header ids: kept whole if they fit, else dropped (None), never truncated.
_OPTIONAL_ID_FIELDS = ("rfc_message_id",)
# Free-text String columns copied from InboundMessage, truncated to the model's column limit.
_TEXT_FIELDS = ("sender", "subject")
# Rejected ids go into the audit row so the message can be found; keep each one short.
REJECTED_ID_MAX = 64


@dataclass(frozen=True)
class Batch:
    """Messages to store, all from one mailbox."""

    mailbox: str  # what `messages.provider` gets
    stored_as: tuple[str, ...]  # every value under which one of them may be stored already
    messages: list[InboundMessage]
    # IMAP ids change when a server resets UIDVALIDITY, so there a message with a Message-ID is
    # also known by its sender, Message-ID, subject and body (ADR 0032).
    known_by_content: bool = False


@dataclass(frozen=True)
class Admission:
    """Whether the batch may be stored, and what the audit row says about the decision."""

    store: bool = True
    quiet: bool = False  # nothing to audit: a refusal that the caller reports
    refs: dict[str, Any] | None = None


@dataclass(frozen=True)
class IngestResult:
    fetched: int
    stored: int
    duplicates: int
    rejected: int
    message_ids: tuple[str, ...]
    rejected_provider_ids: tuple[str, ...] = ()
    documents_stored: int = 0
    documents_reused: int = 0  # bytes the org already had
    attachment_rejections: tuple[str, ...] = ()  # domain.documents.Rejection codes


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


def _to_row(org_id: str, mailbox: str, source: str, m: InboundMessage) -> Message:
    text = {f: _clean(getattr(m, f), column_limit(f)) for f in _TEXT_FIELDS}
    return Message(
        org_id=org_id,
        provider=mailbox,
        provider_id=m.provider_id,
        thread_id=m.thread_id,
        body=_clean(m.body, None),
        received_at=_utc(m.received_at),
        source=source,
        rfc_message_id=_message_id_header(m.rfc_message_id),
        **text,
    )


def _rejected_ref(provider_id: object) -> str:
    """A short, PII-masked, NUL-free form of a rejected id for the audit row."""
    ref = mask(_clean(str(provider_id), REJECTED_ID_MAX))
    return ref if is_safe_ref(ref) else "<redacted>"  # never let the audit write itself fail


def _existing_ids(session: Session, org_id: str, stored_as: tuple[str, ...], ids: list[str]) -> set[str]:
    if not ids:
        return set()
    query = select(Message.provider_id).where(
        Message.org_id == org_id,
        Message.provider.in_(stored_as),
        Message.provider_id.in_(set(ids)),
    )
    return set(session.scalars(query))


def _content_key(row: Message) -> tuple[str, str, str, str] | None:
    if row.rfc_message_id is None:
        return None  # nothing that tells two equal messages apart: store it
    return (row.sender, row.rfc_message_id, row.subject, row.body)


def _stored_content(session: Session, org_id: str, batch: Batch, source: str) -> set[tuple]:
    """The content keys of stored messages that share a Message-ID with one of the batch."""
    ids = {v for m in batch.messages if (v := _message_id_header(m.rfc_message_id))}
    if not (batch.known_by_content and ids):
        return set()
    query = select(Message).where(
        Message.org_id == org_id,
        Message.provider.in_(batch.stored_as),
        Message.source == source,
        Message.rfc_message_id.in_(ids),
    )
    return {_content_key(row) for row in session.scalars(query)}


def fetch_and_store(
    session: Session,
    provider: MailProvider,
    *,
    org_id: str,
    since: datetime,
    actor: str = "system",
    quiet_if_unchanged: bool = False,
) -> IngestResult:
    """Fetch the mailbox's messages newer than `since` and store them (`store_messages`)."""

    def collect() -> Batch:
        mailbox = require_mailbox(provider.mailbox)  # first: nothing is downloaded for an unknown one
        stored_as = stored_values(mailbox)
        if not mailbox.startswith("imap:"):
            return Batch(mailbox, stored_as, provider.fetch_new(since))

        def stored(provider_ids: list[str]) -> set[str]:
            have = _existing_ids(session, org_id, stored_as, provider_ids)
            session.commit()  # no transaction stays open while the bodies are downloaded
            return have

        return Batch(mailbox, stored_as, provider.fetch_new(since, stored=stored), known_by_content=True)

    return store_messages(
        session,
        collect,
        org_id=org_id,
        entity=f"provider:{provider.name}",
        source="email",
        actor=actor,
        refs={"since": since},
        quiet_if_unchanged=quiet_if_unchanged,
    )


def store_messages(
    session: Session,
    collect: Callable[[], Batch],
    *,
    org_id: str,
    entity: str,
    source: str,
    actor: str = "system",
    refs: dict[str, Any] | None = None,
    quiet_if_unchanged: bool = False,
    admit: Callable[[], Admission] | None = None,
) -> IngestResult:
    """The one way messages get in: insert the ones `collect` gives that are not stored yet, with
    their attachments, and write one audit row. With `quiet_if_unchanged` (the worker, which fetches
    again and again), a fetch that stores and refuses nothing writes none.

    No network call happens inside a database transaction (ADR 0008): the new messages are found
    first and that read is committed, then every attachment is downloaded and checked, then one
    transaction stores documents, messages, links and the audit row together.

    `admit` runs in that last transaction, before anything is written: what it locks stays locked,
    and what it reads stays true, until the rows and the audit row are committed together.

    Commits the session. If fetching or storing fails, nothing from the batch is kept, a
    `mail.fetch_failed` audit row (with the failing stage) is committed, and the error is re-raised.
    Messages whose ids don't fit their columns are skipped and listed as `rejected_provider_ids`.

    Raises ValueError for an `org_id` that is not a slug or UUID, before anything is fetched or
    written: org ids are stored unmasked in the audit trail, so they must not carry PII.
    """
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")
    started = time.monotonic()
    base_refs = {"org_id": org_id, **(refs or {})}

    def elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    stage = "fetch"
    try:
        batch = collect()
        inbound = batch.messages
        stage = "store"
        stored: list[Message] = []
        rejected: list[str] = []
        new: list[tuple[InboundMessage, Downloaded]] = []
        seen = _existing_ids(session, org_id, batch.stored_as, [m.provider_id for m in inbound])
        content = _stored_content(session, org_id, batch, source)
        session.commit()  # ends the read transaction before any download
        stage = "attachments"
        for m in inbound:
            if not _ids_fit(m):
                rejected.append(_rejected_ref(m.provider_id))
                continue
            if m.provider_id in seen:
                continue
            seen.add(m.provider_id)
            if batch.known_by_content:
                key = _content_key(_to_row(org_id, batch.mailbox, source, m))
                if key is not None:
                    if key in content:
                        continue
                    content.add(key)
            new.append((m, download(m)))
        stage = "store"
        admission = admit() if admit else Admission()
        if not admission.store:
            new = []
        documents = store_documents(session, org_id, {f.sha256: f for _, d in new for f in d.files})
        for m, downloaded in new:
            row = _to_row(org_id, batch.mailbox, source, m)
            try:
                # Savepoint per row: a concurrent insert of the same id only skips that row.
                with session.begin_nested():
                    session.add(row)
                    session.flush()
            except IntegrityError:
                # A duplicate only if the row now exists; any other constraint failure is a real error.
                if m.provider_id not in _existing_ids(session, org_id, batch.stored_as, [m.provider_id]):
                    raise
                continue
            stored.append(row)
            session.add_all(
                MessageAttachment(
                    org_id=org_id,
                    message_id=row.id,
                    document_id=documents[f.sha256].id,
                    filename=f.filename,
                )
                for f in downloaded.files
            )
        session.flush()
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

    new_document_ids = [d.id for d in documents.values() if d.created]
    result = IngestResult(
        fetched=len(inbound),
        stored=len(stored),
        duplicates=len(inbound) - len(stored) - len(rejected),
        rejected=len(rejected),
        message_ids=tuple(str(r.id) for r in stored),
        rejected_provider_ids=tuple(rejected),
        documents_stored=len(new_document_ids),
        documents_reused=len(documents) - len(new_document_ids),
        attachment_rejections=tuple(r.value for _, d in new for r in d.rejections),
    )
    if admission.quiet:
        session.commit()
        return result
    if quiet_if_unchanged and not (stored or rejected or result.attachment_rejections):
        session.commit()
        return result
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
            # Codes and ids only: a file name can contain a person's name.
            "document_ids": new_document_ids,
            "documents_reused": result.documents_reused,
            "attachment_rejections": list(result.attachment_rejections),
            **(admission.refs or {}),
        },
        latency_ms=elapsed_ms(),
    )
    # Not in the try block on purpose. The audit row and the messages commit together, so a
    # failed commit loses both and never leaves stored mail without its audit row. A fallback
    # `mail.fetch_failed` write here would most likely fail the same way (connection lost,
    # database down), so the error propagates to the caller and the next run retries the window.
    session.commit()
    return result
