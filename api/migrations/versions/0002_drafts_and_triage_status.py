"""drafts and messages.triage_status

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("messages") as batch:
        batch.add_column(sa.Column("triage_status", sa.String(16), server_default="new", nullable=False))
    op.create_index("ix_messages_org_triage_status", "messages", ["org_id", "triage_status"])

    op.create_table(
        "drafts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("category_confidence", sa.Float(), nullable=False),
        sa.Column("urgency", sa.String(16), nullable=False),
        sa.Column("citations", JSONType, nullable=False),
        sa.Column("guardrail_flags", JSONType, nullable=False),
        sa.Column("guardrail_reasons", JSONType, nullable=False),
        sa.Column("auto_send_allowed", sa.Boolean(), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("reviewed_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], name="fk_drafts_message_id_messages"),
        sa.PrimaryKeyConstraint("id", name="pk_drafts"),
        sa.UniqueConstraint("message_id", name="uq_drafts_message_id"),
    )
    op.create_index("ix_drafts_org_id", "drafts", ["org_id"])
    op.create_index("ix_drafts_status", "drafts", ["status"])


def downgrade() -> None:
    op.drop_index("ix_drafts_status", table_name="drafts")
    op.drop_index("ix_drafts_org_id", table_name="drafts")
    op.drop_table("drafts")
    op.drop_index("ix_messages_org_triage_status", table_name="messages")
    with op.batch_alter_table("messages") as batch:
        batch.drop_column("triage_status")
