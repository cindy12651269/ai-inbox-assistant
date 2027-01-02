"""invoices that a person confirmed, on their way to the accounting program

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-02

At most one row per extraction (ADR 0048). It holds the confirmed values, because it is the record of
what was sent, and the accounting program's ids. inbox_app may not delete one. The code before 0023
runs on this schema and creates no invoice. The downgrade drops the table, and with it the record of
what was sent: a later upgrade does not know which extractions have an invoice already, and its rows
get new ids, so it could make a second one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"
POSTGRES = (
    "ALTER TABLE invoices ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE invoices FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON invoices USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON invoices FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON invoices TO inbox_app",
)


def upgrade() -> None:
    op.create_table(
        "invoices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("extraction_version", sa.Integer(), nullable=False),
        sa.Column("extraction_status", sa.String(16), nullable=False),
        sa.Column("confirmed_by", sa.String(255), nullable=False),
        sa.Column("customer_name", sa.String(500), nullable=False),
        sa.Column("number", sa.String(200), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("total", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("request_round", sa.Integer(), nullable=False),
        sa.Column("create_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("customer_external_id", sa.String(64), nullable=True),
        sa.Column("invoice_external_id", sa.String(64), nullable=True),
        sa.Column("external_number", sa.String(64), nullable=True),
        sa.Column("external_total", sa.Numeric(15, 2), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_invoices"),
        sa.UniqueConstraint("extraction_id", name="uq_invoices_extraction"),
        sa.ForeignKeyConstraint(
            ["extraction_id", "org_id"],
            ["extractions.id", "extractions.org_id"],
            name="fk_invoices_extraction_org",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'sending', 'synced', 'failed', 'cancelled')", name="state_valid"
        ),
        sa.CheckConstraint(
            "extraction_status IN ('validated', 'approved', 'corrected')",
            name="extraction_status_invoiceable",
        ),
        sa.CheckConstraint("(state = 'sending') = (claimed_at IS NOT NULL)", name="claim_complete"),
        sa.CheckConstraint("(state = 'synced') = (invoice_external_id IS NOT NULL)", name="synced_complete"),
        sa.CheckConstraint("total > 0", name="total_positive"),
    )
    op.create_index("ix_invoices_org_state_next", "invoices", ["org_id", "state", "next_attempt_at"])
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("invoices")
