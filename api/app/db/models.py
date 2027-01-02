from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType
from app.domain.crm import SyncState
from app.domain.drafts import DraftStatus
from app.domain.extraction import ExtractionStatus
from app.domain.extraction_push import PUSHED, DeliveryState
from app.domain.fields import MAX_VALUE_CHARS
from app.domain.invoices import INVOICEABLE, MAX_CUSTOMER_NAME, InvoiceState
from app.domain.notices import MAX_ADDRESS, NoticeState, NoticeType
from app.domain.tasks import TaskKind, TaskStatus
from app.domain.triage import UrgencyLevel

DRAFT_STATUSES = tuple(s.value for s in DraftStatus)
DRAFT_STATUS_CHECK = "status IN (" + ", ".join(f"'{s}'" for s in DRAFT_STATUSES) + ")"
EXTRACTION_STATUS_CHECK = "status IN (" + ", ".join(f"'{s.value}'" for s in ExtractionStatus) + ")"
DELIVERY_STATE_CHECK = "state IN (" + ", ".join(f"'{s.value}'" for s in DeliveryState) + ")"
PUSHED_STATUS_CHECK = "extraction_status IN (" + ", ".join(f"'{s.value}'" for s in PUSHED) + ")"
SYNC_STATE_CHECK = "state IN (" + ", ".join(f"'{s.value}'" for s in SyncState) + ")"
INVOICE_STATE_CHECK = "state IN (" + ", ".join(f"'{s.value}'" for s in InvoiceState) + ")"
INVOICEABLE_CHECK = "extraction_status IN (" + ", ".join(f"'{s.value}'" for s in INVOICEABLE) + ")"
NOTICE_STATE_CHECK = "state IN (" + ", ".join(f"'{s.value}'" for s in NoticeState) + ")"
NOTICE_TYPE_CHECK = "type IN (" + ", ".join(f"'{t.value}'" for t in NoticeType) + ")"
TASK_KIND_CHECK = "kind IN (" + ", ".join(f"'{k.value}'" for k in TaskKind) + ")"
TASK_STATUS_CHECK = "status IN (" + ", ".join(f"'{s.value}'" for s in TaskStatus) + ")"
TASK_URGENCY_CHECK = "urgency IN (" + ", ".join(f"'{u.value}'" for u in UrgencyLevel) + ")"


# A queued send is whole or absent (migration 0016).
SEND_REQUEST_COLUMNS = (
    "send_request_id",
    "send_requested_by",
    "send_requested_at",
    "send_request_hash",
    "send_request_version",
    "send_expires_at",
)
SEND_REQUEST_CHECK = " OR ".join(
    "(" + " AND ".join(f"{c} IS {null}" for c in SEND_REQUEST_COLUMNS) + ")" for null in ("NULL", "NOT NULL")
)
_QUEUED = text("send_request_id IS NOT NULL")
CONTACT_PAUSE_CHECK = (
    "(paused AND paused_by IS NOT NULL AND paused_at IS NOT NULL)"
    " OR (NOT paused AND paused_by IS NULL AND paused_at IS NULL)"
)


def _now() -> datetime:
    return datetime.now(UTC)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("org_id", "provider", "provider_id", name="uq_messages_org_provider_id"),
        Index("ix_messages_org_received", "org_id", "received_at"),
        Index("ix_messages_org_triage_status", "org_id", "triage_status"),
        UniqueConstraint("id", "org_id", name="uq_messages_id_org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    provider_id: Mapped[str] = mapped_column(String(255))
    thread_id: Mapped[str] = mapped_column(String(255))
    sender: Mapped[str] = mapped_column(String(512))
    subject: Mapped[str] = mapped_column(String(1024))
    body: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(16), default="email")
    # The RFC 5322 Message-ID header, for In-Reply-To / References on the reply. Null if unknown.
    rfc_message_id: Mapped[str | None] = mapped_column(String(512))
    # new -> processing (claimed by one run) -> drafted (a pending draft exists) | needs_human
    # (the flow stopped; see audit_log). A failed run puts it back to new.
    triage_status: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    # When the current run claimed it; a claim older than the lease may be taken over (ADR 0006).
    triage_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DraftRecord(Base):
    """An AI draft and its review and send state. Status values come from `domain.drafts.DraftStatus`;
    every change goes through `domain.drafts.transition` (ADR 0007)."""

    __tablename__ = "drafts"
    __table_args__ = (
        CheckConstraint(DRAFT_STATUS_CHECK, name="status_valid"),
        CheckConstraint(SEND_REQUEST_CHECK, name="send_request_complete"),
        Index(
            "ix_drafts_org_send_queue",
            "org_id",
            "send_not_before",
            postgresql_where=_QUEUED,
            sqlite_where=_QUEUED,
        ),
        Index("uq_drafts_id_org", "id", "org_id", unique=True),
        Index("ix_drafts_org_status_created", "org_id", "status", "created_at", "id"),
        ForeignKeyConstraint(
            ["message_id", "org_id"], ["messages.id", "messages.org_id"], name="fk_drafts_message_org"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    # One draft per message: rerunning the flow can never create a second one.
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    body: Mapped[str] = mapped_column(Text)
    # The AI's text as first drafted; `body` holds the reviewer's edit, if any.
    original_body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(16))
    category_confidence: Mapped[float] = mapped_column(Float)
    urgency: Mapped[str] = mapped_column(String(16))
    # [{"id": ..., "source": ..., "text": ...}] for every KB passage the draft cites.
    citations: Mapped[list[dict[str, str]]] = mapped_column(JSONType, default=list)
    # Every passage retrieved for the draft (cited or not), so the guardrail can be re-run on edit.
    retrieved_passage_ids: Mapped[list[str]] = mapped_column(JSONType, default=list)
    guardrail_flags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    guardrail_reasons: Mapped[list[str]] = mapped_column(JSONType, default=list)
    auto_send_allowed: Mapped[bool] = mapped_column(Boolean)
    model: Mapped[str] = mapped_column(String(128))
    reviewed_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    # Optimistic lock: every change is `UPDATE ... WHERE version = :expected` and bumps it.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # Approval binds to content: SHA-256 of the approved body. The send layer refuses a mismatch.
    approved_body_hash: Mapped[str | None] = mapped_column(String(64))
    approved_by: Mapped[str | None] = mapped_column(String(255))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [{"flag": ..., "by": ..., "at": ..., "body_hash": ...}]: who acknowledged which guardrail flag.
    flag_acks: Mapped[list[dict[str, str]]] = mapped_column(JSONType, default=list)
    rejection_reason: Mapped[str | None] = mapped_column(String(1000))

    # Send state. `outbound_message_id` is the one Message-ID used on every attempt (ADR 0007).
    outbound_message_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    send_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    send_not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    send_error: Mapped[str | None] = mapped_column(String(512))

    # The queued send, if any (domain.send_queue, ADR 0035); it is due at `send_not_before`. Without
    # a request, `send_not_before` alone never sends anything. Every transition clears these.
    send_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    send_requested_by: Mapped[str | None] = mapped_column(String(255))
    send_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_request_hash: Mapped[str | None] = mapped_column(String(64))
    send_request_version: Mapped[int | None] = mapped_column(Integer)
    send_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Contact(Base):
    """Who may be contacted on which channel: the send layer's consent source.

    No row for a recipient means no consent: sending to them is blocked. Email, name, phone and last
    interaction are personal data. The last three come from the CSV import only (ADR 0036).
    """

    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("org_id", "email", name="uq_contacts_org_email"),
        CheckConstraint("substr(phone, 1, 1) = '+' AND length(phone) BETWEEN 9 AND 16", name="phone_e164"),
        CheckConstraint(CONTACT_PAUSE_CHECK, name="pause_complete"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    email: Mapped[str] = mapped_column(String(512))  # stored lowercased
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    consents: Mapped[list[str]] = mapped_column(JSONType, default=list)  # domain.consent.Channel values
    # Channels taken back, never one that is in `consents`. Empty also for what was revoked before
    # migration 0018. "Never asked" is in neither list.
    revoked: Mapped[list[str]] = mapped_column(JSONType, default=list, server_default="[]")
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Set by hand (ADR 0039). Who and when are there exactly while it is paused.
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    paused_by: Mapped[str | None] = mapped_column(String(255))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(16))  # E.164
    last_interaction_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OrgAutomation(Base):
    """Whether an org has stopped all sending, and who changed that last (ADR 0039). No row: never
    paused. `version` is the optimistic lock; the absent row counts as version 0."""

    __tablename__ = "org_automation"
    __table_args__ = (CheckConstraint("version >= 1", name="version_positive"),)

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    paused: Mapped[bool] = mapped_column(Boolean)
    changed_by: Mapped[str] = mapped_column(String(255))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer)


class SendWorker(Base):
    """When a worker that sends queued replies was last seen (#186). No row: never."""

    __tablename__ = "send_workers"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ContactMemory(Base):
    """One short fact about a contact, with its source (task 1.8, ADR 0020).

    Keyed by `contact_key` (a pseudonymous hash, `domain.memory.contact_key`), never by address. The
    text is stored masked. Deleting a memory deletes the row. `version` is the optimistic lock.
    """

    __tablename__ = "contact_memories"
    __table_args__ = (
        CheckConstraint("source IN ('message', 'review_edit', 'manual')", name="source_valid"),
        CheckConstraint("length(text) BETWEEN 1 AND 500", name="text_length"),
        Index("ix_contact_memories_org_contact", "org_id", "contact_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    contact_key: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16))
    source_ref: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # the message or draft it came from
    created_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Task(Base):
    """A to-do, a callback request or an urgent-message marker (task 1.9, ADR 0022).

    The title is stored masked. `dedupe_key` is unique per org, so the urgent task of a message
    exists once however often the flow reruns. `notified_at` is the claim that a Slack notice was
    sent: it makes a notification at-most-once. `version` is the optimistic lock.
    """

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(TASK_KIND_CHECK, name="kind_valid"),
        CheckConstraint(TASK_STATUS_CHECK, name="status_valid"),
        CheckConstraint(TASK_URGENCY_CHECK, name="urgency_valid"),
        CheckConstraint("length(title) BETWEEN 1 AND 200", name="title_length"),
        UniqueConstraint("org_id", "dedupe_key", name="uq_tasks_org_dedupe_key"),
        Index("ix_tasks_org_status_created", "org_id", "status", "created_at", "id"),
        ForeignKeyConstraint(
            ["message_id", "org_id"], ["messages.id", "messages.org_id"], name="fk_tasks_message_org"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    title: Mapped[str] = mapped_column(Text)
    urgency: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal")
    dedupe_key: Mapped[str | None] = mapped_column(String(80))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Document(Base):
    """A stored file. The same bytes are stored once per org, however many messages carry them;
    another org never shares the row (ADR 0008)."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("org_id", "sha256", name="uq_documents_org_sha256"),
        UniqueConstraint("id", "org_id", name="uq_documents_id_org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    content_type: Mapped[str] = mapped_column(String(64))  # from the bytes, not the sender
    size_bytes: Mapped[int] = mapped_column(Integer)
    # Deferred: listing documents must not load every file.
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MessageAttachment(Base):
    """Which message carried which document, under which file name."""

    __tablename__ = "message_attachments"
    __table_args__ = (
        UniqueConstraint("message_id", "document_id", name="uq_message_attachments_message_document"),
        ForeignKeyConstraint(
            ["message_id", "org_id"],
            ["messages.id", "messages.org_id"],
            name="fk_message_attachments_message_org",
        ),
        ForeignKeyConstraint(
            ["document_id", "org_id"],
            ["documents.id", "documents.org_id"],
            name="fk_message_attachments_document_org",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    # The sender's file name: may contain a person's name, so it is never logged or audited.
    filename: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Extraction(Base):
    """The fields read from a document, and their review state (ADR 0008)."""

    __tablename__ = "extractions"
    __table_args__ = (
        CheckConstraint(EXTRACTION_STATUS_CHECK, name="status_valid"),
        Index("ix_extractions_org_status_created", "org_id", "status", "created_at", "id"),
        ForeignKeyConstraint(
            ["document_id", "org_id"],
            ["documents.id", "documents.org_id"],
            name="fk_extractions_document_org",
        ),
        UniqueConstraint("id", "org_id", name="uq_extractions_id_org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    # One extraction per document: a concurrent or repeated run can never create a second one.
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True)
    status: Mapped[str] = mapped_column(String(16))
    doc_type: Mapped[str] = mapped_column(String(16))
    # [{"name", "value", "confidence", "page"}] for every field in domain.extraction.FIELD_NAMES.
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    # As first extracted; `fields` holds the reviewer's corrections, if any.
    original_fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    issues: Mapped[list[dict[str, str]]] = mapped_column(JSONType, default=list)  # [{"field", "problem"}]
    ocr_engine: Mapped[str] = mapped_column(String(128))
    # Optimistic lock, as on drafts.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    reviewed_by: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ExtractionDelivery(Base):
    """One extraction version on its way to the customer's webhook (ADR 0042). The id is the event id,
    the same on every attempt. No payload and no field value: they are read again before each attempt."""

    __tablename__ = "extraction_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "extraction_id", "extraction_version", name="uq_extraction_deliveries_extraction_version"
        ),
        ForeignKeyConstraint(
            ["extraction_id", "org_id"],
            ["extractions.id", "extractions.org_id"],
            name="fk_extraction_deliveries_extraction_org",
        ),
        CheckConstraint(DELIVERY_STATE_CHECK, name="state_valid"),
        CheckConstraint(PUSHED_STATUS_CHECK, name="extraction_status_pushed"),
        CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
        Index("ix_extraction_deliveries_org_state_next", "org_id", "state", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    extraction_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    extraction_version: Mapped[int] = mapped_column(Integer)
    extraction_status: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # since it was queued or sent again
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)  # of the last attempt, like error_code
    error_code: Mapped[str | None] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic lock: every write adds one
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CrmSync(Base):
    """One approved draft on its way to the customer's CRM (ADR 0046). No customer data: what is sent
    is read again on each attempt."""

    __tablename__ = "crm_syncs"
    __table_args__ = (
        UniqueConstraint("draft_id", name="uq_crm_syncs_draft_id"),
        ForeignKeyConstraint(
            ["draft_id", "org_id"], ["drafts.id", "drafts.org_id"], name="fk_crm_syncs_draft_org"
        ),
        CheckConstraint(SYNC_STATE_CHECK, name="state_valid"),
        CheckConstraint("(state = 'syncing') = (claimed_at IS NOT NULL)", name="claim_complete"),
        Index("ix_crm_syncs_org_state_next", "org_id", "state", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    state: Mapped[str] = mapped_column(String(16))
    # contact | interaction | task:<task id> -> the CRM's id. Null: begun, and the outcome is not known.
    steps: Mapped[dict[str, str | None]] = mapped_column(JSONType, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # since it was queued or tried again
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)  # of the last attempt, like error_code
    error_code: Mapped[str | None] = mapped_column(String(32))  # or why it was skipped
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic lock: every write adds one
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Invoice(Base):
    """An invoice that a person confirmed, on its way to the accounting program (ADR 0048), and the
    record of what was sent: so unlike a delivery it holds the values. One per extraction. The id is in
    the request ids and in the invoice's private note, which is how an earlier try is found again."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("extraction_id", name="uq_invoices_extraction"),
        ForeignKeyConstraint(
            ["extraction_id", "org_id"],
            ["extractions.id", "extractions.org_id"],
            name="fk_invoices_extraction_org",
        ),
        CheckConstraint(INVOICE_STATE_CHECK, name="state_valid"),
        CheckConstraint(INVOICEABLE_CHECK, name="extraction_status_invoiceable"),
        CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
        CheckConstraint("(state = 'synced') = (invoice_external_id IS NOT NULL)", name="synced_complete"),
        CheckConstraint("total > 0", name="total_positive"),
        Index("ix_invoices_org_state_next", "org_id", "state", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    extraction_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    extraction_version: Mapped[int] = mapped_column(Integer)
    extraction_status: Mapped[str] = mapped_column(String(16))
    confirmed_by: Mapped[str] = mapped_column(String(255))
    # The confirmed values. Never changed once it is synced.
    customer_name: Mapped[str] = mapped_column(String(MAX_CUSTOMER_NAME))
    number: Mapped[str | None] = mapped_column(String(MAX_VALUE_CHARS))
    issue_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # since it was confirmed or tried again
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)  # of the last attempt, like error_code
    error_code: Mapped[str | None] = mapped_column(String(32))
    request_round: Mapped[int] = mapped_column(Integer, default=0)  # see domain.accounting.NewInvoice
    # When the invoice's create was first begun. From then on an earlier result is looked for first.
    create_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the accounting program gave.
    customer_external_id: Mapped[str | None] = mapped_column(String(64))
    invoice_external_id: Mapped[str | None] = mapped_column(String(64))
    external_number: Mapped[str | None] = mapped_column(String(64))
    external_total: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic lock: every write adds one
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class KbDocument(Base):
    """A knowledge-base file of one org, by name (ADR 0014)."""

    __tablename__ = "kb_documents"
    __table_args__ = (
        UniqueConstraint("org_id", "source", name="uq_kb_documents_org_source"),
        UniqueConstraint("id", "org_id", name="uq_kb_documents_id_org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(120))
    sha256: Mapped[str] = mapped_column(String(64))  # of the masked chunks
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class KbChunk(Base):
    """One masked passage and its embedding. Vectors are only comparable within one
    `embedding_model`: the column has no fixed dimension, so every vector query must filter by it."""

    __tablename__ = "kb_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "org_id"],
            ["kb_documents.id", "kb_documents.org_id"],
            name="fk_kb_chunks_document_org",
        ),
        UniqueConstraint("document_id", "position", name="uq_kb_chunks_document_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(JSON().with_variant(Vector(), "postgresql"))
    embedding_model: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Org(Base):
    """A customer organization. Written by the owner only (ADR 0025)."""

    __tablename__ = "orgs"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Member(Base):
    """Which org a signed-in user acts for, and as what. `user_id` is the token's `sub`."""

    __tablename__ = "members"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'reviewer')", name="role_valid"),
        UniqueConstraint("user_id", "org_id", name="uq_members_user_org"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), ForeignKey("orgs.org_id"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NoticeSetting(Base):
    """Which emails a member wants from us (ADR 0047). No row: none. The address is the one of their
    own sign-in, kept only while something is on, and never shown to another member."""

    __tablename__ = "notice_settings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["members.user_id", "members.org_id"],
            name="fk_notice_settings_member",
            ondelete="CASCADE",
        ),
        CheckConstraint("(invoice OR digest) = (email IS NOT NULL)", name="email_while_on"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    email: Mapped[str | None] = mapped_column(String(MAX_ADDRESS))
    invoice: Mapped[bool] = mapped_column(Boolean)
    digest: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Notice(Base):
    """One email to one member, on its way (ADR 0047). The id is the idempotency key. No address and no
    text: both are made right before each attempt."""

    __tablename__ = "notices"
    __table_args__ = (
        UniqueConstraint("org_id", "user_id", "dedupe_key", name="uq_notices_org_user_key"),
        CheckConstraint(NOTICE_TYPE_CHECK, name="type_valid"),
        CheckConstraint(NOTICE_STATE_CHECK, name="state_valid"),
        CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
        Index("ix_notices_org_state_next", "org_id", "state", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    type: Mapped[str] = mapped_column(String(16))
    dedupe_key: Mapped[str] = mapped_column(String(300))  # the day, or Stripe's invoice id
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # not sent from then on
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(Integer)  # of the last attempt, like error_code
    error_code: Mapped[str | None] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic lock: every write adds one
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Usage(Base):
    """One message counted against its org's monthly cap (task 2.3, ADR 0027)."""

    __tablename__ = "usage"
    __table_args__ = (
        UniqueConstraint("org_id", "message_id", name="uq_usage_org_message"),
        ForeignKeyConstraint(
            ["message_id", "org_id"], ["messages.id", "messages.org_id"], name="fk_usage_message_org"
        ),
        CheckConstraint("length(period) = 7", name="period_length"),
        Index("ix_usage_org_period", "org_id", "period"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), ForeignKey("orgs.org_id"))
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    period: Mapped[str] = mapped_column(String(7))  # "YYYY-MM", in UTC
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Subscription(Base):
    """An org's Stripe customer and subscription, in test mode. No row means Free."""

    __tablename__ = "subscriptions"

    org_id: Mapped[str] = mapped_column(String(64), ForeignKey("orgs.org_id"), primary_key=True)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    checkout_session_id: Mapped[str | None] = mapped_column(String(255))  # the one still open, if any
    status: Mapped[str] = mapped_column(String(32), default="none", server_default="none")
    # When the fetch that gave `status` was started: an older answer never replaces a newer one.
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StripeEvent(Base):
    """A webhook event that has been handled, so that a repeat does nothing."""

    __tablename__ = "stripe_events"

    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), ForeignKey("orgs.org_id"), index=True)
    type: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TriageStep(Base):
    """The validated output of one model step of a triage run that has not stored its outcome yet
    (task 2.6). Ids, a hash and model output only: never the message's text or an address."""

    __tablename__ = "triage_steps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id", "org_id"],
            ["messages.id", "messages.org_id"],
            name="fk_triage_steps_message_org",
        ),
        CheckConstraint("step IN ('classify', 'urgency', 'draft')", name="step_valid"),
        CheckConstraint("length(key_hash) = 64", name="key_hash_length"),
    )

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    message_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    step: Mapped[str] = mapped_column(String(16), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of everything the call depends on
    output: Mapped[dict[str, Any]] = mapped_column(JSONType)
    model: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DemoSession(Base):
    """A visitor of the public demo. Its org is the only kind that expiry may delete (ADR 0015)."""

    __tablename__ = "demo_sessions"

    org_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DemoUsage(Base):
    """One accepted demo email and the tokens it used, for the rate limits. No personal data."""

    __tablename__ = "demo_usage"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    ip_hash: Mapped[str] = mapped_column(String(64))  # keyed hash, never the address
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, default=_now)
    tokens: Mapped[int] = mapped_column(Integer)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    actor: Mapped[str] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity: Mapped[str] = mapped_column(String(255))
    model: Mapped[str | None] = mapped_column(String(128))
    tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    # Whose row this is. NULL: a system row that belongs to no org (ADR 0025).
    org_id: Mapped[str | None] = mapped_column(String(64), index=True)
