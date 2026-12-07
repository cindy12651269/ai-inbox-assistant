from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType


def _now() -> datetime:
    return datetime.now(UTC)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("org_id", "provider", "provider_id", name="uq_messages_org_provider_id"),
        Index("ix_messages_org_received", "org_id", "received_at"),
        Index("ix_messages_org_triage_status", "org_id", "triage_status"),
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
    # new -> processing (claimed by one run) -> drafted (a pending draft exists) | needs_human
    # (the flow stopped; see audit_log). A failed run puts it back to new.
    triage_status: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    # When the current run claimed it; a claim older than the lease may be taken over (ADR 0006).
    triage_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DraftRecord(Base):
    """An AI draft awaiting human review. Status values come from `domain.drafts.DraftStatus`."""

    __tablename__ = "drafts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), index=True)
    # One draft per message: rerunning the flow can never create a second one.
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("messages.id"), unique=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(16))
    category_confidence: Mapped[float] = mapped_column(Float)
    urgency: Mapped[str] = mapped_column(String(16))
    # [{"id": ..., "source": ...}] for every KB passage the draft cites.
    citations: Mapped[list[dict[str, str]]] = mapped_column(JSONType, default=list)
    guardrail_flags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    guardrail_reasons: Mapped[list[str]] = mapped_column(JSONType, default=list)
    auto_send_allowed: Mapped[bool] = mapped_column(Boolean)
    model: Mapped[str] = mapped_column(String(128))
    reviewed_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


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
