"""when a worker that sends queued replies was last seen, per org

Revision ID: 0019
Revises: 0018
Create Date: 2027-01-01

One row per org, overwritten by `worker --send-queued` at most once a minute. No row: none was ever
seen. inbox_app may not delete one. The code before 0019 runs on this schema; a worker of that code is
not seen until it is restarted. The downgrade loses nothing that a running worker does not write again.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"
POSTGRES = (
    "ALTER TABLE send_workers ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE send_workers FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON send_workers USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON send_workers FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON send_workers TO inbox_app",
)


def upgrade() -> None:
    op.create_table(
        "send_workers",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", name="pk_send_workers"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    op.drop_table("send_workers")
