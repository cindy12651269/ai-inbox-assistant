"""tasks: to-dos, callback requests and urgent-message markers, with an optimistic lock

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


class DowngradeRefused(RuntimeError):
    """The downgrade would delete stored tasks."""


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), server_default="open", nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("urgency", sa.String(16), server_default="normal", nullable=False),
        sa.Column("dedupe_key", sa.String(80), nullable=True),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tasks"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], name="fk_tasks_message_id_messages"),
        sa.CheckConstraint("kind IN ('todo', 'callback', 'urgent')", name="kind_valid"),
        sa.CheckConstraint("status IN ('open', 'done', 'cancelled')", name="status_valid"),
        sa.CheckConstraint("urgency IN ('low', 'normal', 'high', 'urgent')", name="urgency_valid"),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 200", name="title_length"),
        sa.UniqueConstraint("org_id", "dedupe_key", name="uq_tasks_org_dedupe_key"),
    )
    op.create_index("ix_tasks_org_status_created", "tasks", ["org_id", "status", "created_at", "id"])


def downgrade() -> None:
    """Refuses, and changes nothing, while any task exists (like 0004 and 0008): the rows are
    people's work. Close and export them first, then downgrade."""
    count = op.get_bind().execute(sa.text("SELECT count(*) FROM tasks")).scalar_one()
    if count:
        raise DowngradeRefused(f"cannot downgrade 0009: {count} tasks exist. Delete or export them first.")
    op.drop_index("ix_tasks_org_status_created", table_name="tasks")
    op.drop_table("tasks")
