"""triage_steps: the model outputs of a triage run that has not stored its outcome yet

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-29

One row per message and step, so that a run after a failure calls the model only for what is
missing (task 2.6). Nothing reads or writes the table yet.

The foreign key to `messages` has no ON DELETE action (NO ACTION), like every other key to it:
the code that ends a triage run deletes the rows itself, and so does the demo's expiry, which
counts what it deletes. A forgotten delete then fails loudly instead of being silent. Referential
actions would also run past row level security.

The downgrade drops the rows: all that is lost is a model call made again.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"

# REVOKE first: whatever default privileges gave is replaced by exactly this. UPDATE is for a new
# key replacing a step's old row. No grant on any other table changes.
POSTGRES = (
    "ALTER TABLE triage_steps ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE triage_steps FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON triage_steps USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON triage_steps FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON triage_steps TO inbox_app",
)


def upgrade() -> None:
    op.create_table(
        "triage_steps",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("output", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "message_id", "step", name="pk_triage_steps"),
        sa.ForeignKeyConstraint(
            ["message_id", "org_id"],
            ["messages.id", "messages.org_id"],
            name="fk_triage_steps_message_org",
        ),
        sa.CheckConstraint("step IN ('classify', 'urgency', 'draft')", name="step_valid"),
        sa.CheckConstraint("length(key_hash) = 64", name="key_hash_length"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("triage_steps")
