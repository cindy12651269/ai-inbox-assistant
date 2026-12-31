"""drafts: the request behind a queued send

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-31

Six nullable columns, all set or none: which request, who made it and when, the approved body and
draft version it is for, and when it expires. `send_not_before` stays the time it is due. Nothing is
backfilled: a row that only has `send_not_before` was deferred before the queue existed, nobody
asked for it to leave later, and without a request it never does.

The table keeps its grants and its row level security policy. The code before 0016 runs on this
schema: it ignores the columns, and its claim changes the draft's version, which voids the request.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

COLUMNS = (
    ("send_request_id", sa.Uuid()),
    ("send_requested_by", sa.String(255)),
    ("send_requested_at", sa.DateTime(timezone=True)),
    ("send_request_hash", sa.String(64)),
    ("send_request_version", sa.Integer()),
    ("send_expires_at", sa.DateTime(timezone=True)),
)
ALL_OR_NONE = " OR ".join(
    "(" + " AND ".join(f"{name} IS {null}" for name, _ in COLUMNS) + ")" for null in ("NULL", "NOT NULL")
)
INDEX = "ix_drafts_org_send_queue"


class DowngradeRefused(RuntimeError):
    """The downgrade would drop sends that reviewers are waiting for."""


def upgrade() -> None:
    with op.batch_alter_table("drafts") as batch:
        for name, kind in COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))
        batch.create_check_constraint("send_request_complete", ALL_OR_NONE)
    queued = sa.text("send_request_id IS NOT NULL")
    op.create_index(
        INDEX, "drafts", ["org_id", "send_not_before"], postgresql_where=queued, sqlite_where=queued
    )


def downgrade() -> None:
    """Refuses, and changes nothing, while a send is queued. Stop the worker and cancel them first."""
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:  # so that the count sees every org; a refusal rolls this back
        op.execute("ALTER TABLE drafts NO FORCE ROW LEVEL SECURITY")
    count = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM drafts WHERE send_request_id IS NOT NULL"))
        .scalar_one()
    )
    if count:
        raise DowngradeRefused(f"cannot downgrade 0016: {count} sends are queued. Cancel them first.")
    if postgres:
        op.execute("ALTER TABLE drafts FORCE ROW LEVEL SECURITY")
    op.drop_index(INDEX, table_name="drafts")
    with op.batch_alter_table("drafts") as batch:
        batch.drop_constraint("send_request_complete", type_="check")
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
