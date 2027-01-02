"""approved drafts that the customer's CRM is to hear of

Revision ID: 0022
Revises: 0021
Create Date: 2027-01-02

One row per approved draft (ADR 0046). It holds ids, states and times, no customer data. inbox_app
may not delete one. The code before 0022 runs on this schema and syncs nothing. The downgrade drops
the table: what still waits is lost, and the CRM's ids of finished steps with it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"
POSTGRES = (
    "ALTER TABLE crm_syncs ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE crm_syncs FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON crm_syncs USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON crm_syncs FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON crm_syncs TO inbox_app",
)


def upgrade() -> None:
    # So that a sync cannot cross orgs. An index, because adding a constraint rebuilds the table on SQLite.
    op.create_index("uq_drafts_id_org", "drafts", ["id", "org_id"], unique=True)
    op.create_table(
        "crm_syncs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("steps", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_crm_syncs"),
        sa.UniqueConstraint("draft_id", name="uq_crm_syncs_draft_id"),
        sa.ForeignKeyConstraint(
            ["draft_id", "org_id"], ["drafts.id", "drafts.org_id"], name="fk_crm_syncs_draft_org"
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'syncing', 'synced', 'failed', 'skipped')", name="state_valid"
        ),
        sa.CheckConstraint("(state = 'syncing') = (claimed_at IS NOT NULL)", name="claim_complete"),
    )
    op.create_index("ix_crm_syncs_org_state_next", "crm_syncs", ["org_id", "state", "next_attempt_at"])
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("crm_syncs")
    op.drop_index("uq_drafts_id_org", table_name="drafts")
