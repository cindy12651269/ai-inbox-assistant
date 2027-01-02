"""emails to our own members: who wants which, and the outbox

Revision ID: 0021
Revises: 0020
Create Date: 2027-01-02

`notice_settings` has at most one row per member; no row means that everything is off. It holds the
member's address only while a notice is on, and goes away with the membership. `notices` is the outbox
(ADR 0047): ids, states and times, never an address or a text. inbox_app may not delete from either.

The code before 0021 runs on this schema and sends nothing. The downgrade drops both tables: the
settings are off again after a later upgrade, and what is still queued is lost.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

TABLES = ("notice_settings", "notices")
BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"


def _at(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    with op.batch_alter_table("members") as batch:  # so that a setting cannot cross orgs
        batch.create_unique_constraint("uq_members_user_org", ["user_id", "org_id"])
    op.create_table(
        "notice_settings",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("email", sa.String(254), nullable=True),
        sa.Column("invoice", sa.Boolean(), nullable=False),
        sa.Column("digest", sa.Boolean(), nullable=False),
        _at("updated_at"),
        sa.PrimaryKeyConstraint("user_id", name="pk_notice_settings"),
        sa.ForeignKeyConstraint(
            ["user_id", "org_id"],
            ["members.user_id", "members.org_id"],
            name="fk_notice_settings_member",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("(invoice OR digest) = (email IS NOT NULL)", name="email_while_on"),
    )
    op.create_index("ix_notice_settings_org_id", "notice_settings", ["org_id"])
    op.create_table(
        "notices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("dedupe_key", sa.String(300), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        _at("next_attempt_at"),
        _at("expires_at"),
        _at("claimed_at", nullable=True),
        _at("last_attempt_at", nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        _at("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_notices"),
        sa.UniqueConstraint("org_id", "user_id", "dedupe_key", name="uq_notices_org_user_key"),
        sa.CheckConstraint("type IN ('invoice_paid', 'invoice_failed', 'digest')", name="type_valid"),
        sa.CheckConstraint(
            "state IN ('pending', 'sending', 'sent', 'unknown', 'failed', 'cancelled')", name="state_valid"
        ),
        sa.CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
    )
    op.create_index("ix_notices_org_state_next", "notices", ["org_id", "state", "next_attempt_at"])
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(f"CREATE POLICY org_isolation ON {table} USING ({BOUND}) WITH CHECK ({BOUND})")
            op.execute(f"REVOKE ALL ON {table} FROM inbox_app")
            op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO inbox_app")


def downgrade() -> None:
    op.drop_table("notices")
    op.drop_table("notice_settings")
    with op.batch_alter_table("members") as batch:
        batch.drop_constraint("uq_members_user_org", type_="unique")
