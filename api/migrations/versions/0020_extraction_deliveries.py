"""validated extractions on their way to the customer's webhook

Revision ID: 0020
Revises: 0019
Create Date: 2027-01-02

One row per extraction version that is to be pushed (ADR 0042). It holds ids, states and times, never
a field value. inbox_app may not delete one. The code before 0020 runs on this schema and pushes
nothing. The downgrade drops the table: deliveries still waiting are lost, and are not made again by
a later upgrade.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"
POSTGRES = (
    "ALTER TABLE extraction_deliveries ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE extraction_deliveries FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON extraction_deliveries USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON extraction_deliveries FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON extraction_deliveries TO inbox_app",
)


def upgrade() -> None:
    with op.batch_alter_table("extractions") as batch:  # so that a delivery cannot cross orgs
        batch.create_unique_constraint("uq_extractions_id_org", ["id", "org_id"])
    op.create_table(
        "extraction_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("extraction_version", sa.Integer(), nullable=False),
        sa.Column("extraction_status", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_extraction_deliveries"),
        sa.UniqueConstraint(
            "extraction_id", "extraction_version", name="uq_extraction_deliveries_extraction_version"
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id", "org_id"],
            ["extractions.id", "extractions.org_id"],
            name="fk_extraction_deliveries_extraction_org",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'sending', 'delivered', 'failed', 'cancelled')", name="state_valid"
        ),
        sa.CheckConstraint(
            "extraction_status IN ('validated', 'approved', 'corrected')", name="extraction_status_pushed"
        ),
        sa.CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
    )
    op.create_index(
        "ix_extraction_deliveries_org_state_next",
        "extraction_deliveries",
        ["org_id", "state", "next_attempt_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("extraction_deliveries")
    with op.batch_alter_table("extractions") as batch:
        batch.drop_constraint("uq_extractions_id_org", type_="unique")
