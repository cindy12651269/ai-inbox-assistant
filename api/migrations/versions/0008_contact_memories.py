"""contact memories: per-contact facts with a source and an optimistic lock

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


class DowngradeRefused(RuntimeError):
    """The downgrade would delete stored memories."""


def upgrade() -> None:
    op.create_table(
        "contact_memories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("contact_key", sa.String(64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("source_ref", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_memories"),
        sa.CheckConstraint("source IN ('message', 'review_edit', 'manual')", name="source_valid"),
        sa.CheckConstraint("length(text) BETWEEN 1 AND 500", name="text_length"),
    )
    op.create_index("ix_contact_memories_org_contact", "contact_memories", ["org_id", "contact_key"])


def downgrade() -> None:
    """Refuses, and changes nothing, while any memory exists (like 0004). The older code does not
    know the table, but the rows are people's data: delete them through the API first, or export
    them, then downgrade."""
    count = op.get_bind().execute(sa.text("SELECT count(*) FROM contact_memories")).scalar_one()
    if count:
        raise DowngradeRefused(
            f"cannot downgrade 0008: {count} contact memories exist. Delete or export them first."
        )
    op.drop_index("ix_contact_memories_org_contact", table_name="contact_memories")
    op.drop_table("contact_memories")
