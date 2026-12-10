"""documents: stored attachments, their links to messages, and extracted fields

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

# Frozen here on purpose: a migration must not change when the domain enum does.
STATUSES_0005 = ("validated", "needs_review", "approved", "corrected", "rejected")
STATUS_CHECK = "status IN (" + ", ".join(f"'{s}'" for s in STATUSES_0005) + ")"


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("org_id", "sha256", name="uq_documents_org_sha256"),
    )
    op.create_index("ix_documents_org_id", "documents", ["org_id"])

    op.create_table(
        "message_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_message_attachments"),
        sa.ForeignKeyConstraint(
            ["message_id"], ["messages.id"], name="fk_message_attachments_message_id_messages"
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], name="fk_message_attachments_document_id_documents"
        ),
        sa.UniqueConstraint("message_id", "document_id", name="uq_message_attachments_message_document"),
    )
    op.create_index("ix_message_attachments_org_id", "message_attachments", ["org_id"])
    op.create_index("ix_message_attachments_document_id", "message_attachments", ["document_id"])

    op.create_table(
        "extractions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("doc_type", sa.String(16), nullable=False),
        sa.Column("fields", JSONType, nullable=False),
        sa.Column("original_fields", JSONType, nullable=False),
        sa.Column("issues", JSONType, nullable=False),
        sa.Column("ocr_engine", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("reviewed_by", sa.String(255), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_extractions"),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], name="fk_extractions_document_id_documents"
        ),
        sa.UniqueConstraint("document_id", name="uq_extractions_document_id"),
        sa.CheckConstraint(STATUS_CHECK, name="status_valid"),
    )
    op.create_index("ix_extractions_org_id", "extractions", ["org_id"])
    op.create_index(
        "ix_extractions_org_status_created", "extractions", ["org_id", "status", "created_at", "id"]
    )


def downgrade() -> None:
    """Drops the stored files, their extractions and any review of them. Messages are untouched.

    Unlike 0004, this does not refuse when rows exist: the old code has no use for these tables, so
    nothing can be misread or sent twice. The data is lost, though: back it up first (ADR 0008).
    """
    op.drop_table("extractions")
    op.drop_table("message_attachments")
    op.drop_table("documents")
