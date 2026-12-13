"""public demo: visitor sessions and the usage ledger

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "demo_sessions",
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", name="pk_demo_sessions"),
    )
    op.create_index("ix_demo_sessions_expires_at", "demo_sessions", ["expires_at"])
    op.create_table(
        "demo_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ip_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_demo_usage"),
    )
    op.create_index("ix_demo_usage_created_at", "demo_usage", ["created_at"])


def downgrade() -> None:
    """Drops the demo's bookkeeping. Visitor data in other tables would then never expire, so
    downgrade only an instance whose demo data is no longer wanted."""
    op.drop_table("demo_usage")
    op.drop_table("demo_sessions")
