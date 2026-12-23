"""org ownership: audit_log.org_id, and foreign keys that cannot cross orgs

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

from app.db.audit_backfill import backfill

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

# (child, column, parent, old single-column foreign key, new (column, org_id) foreign key)
LINKS = (
    ("drafts", "message_id", "messages", "fk_drafts_message_id_messages", "fk_drafts_message_org"),
    ("tasks", "message_id", "messages", "fk_tasks_message_id_messages", "fk_tasks_message_org"),
    (
        "message_attachments",
        "message_id",
        "messages",
        "fk_message_attachments_message_id_messages",
        "fk_message_attachments_message_org",
    ),
    (
        "message_attachments",
        "document_id",
        "documents",
        "fk_message_attachments_document_id_documents",
        "fk_message_attachments_document_org",
    ),
    (
        "extractions",
        "document_id",
        "documents",
        "fk_extractions_document_id_documents",
        "fk_extractions_document_org",
    ),
)
PARENTS = (("messages", "uq_messages_id_org"), ("documents", "uq_documents_id_org"))


class BadRows(RuntimeError):
    """Existing rows the new foreign keys would refuse. Nothing is fixed or deleted here."""


def _check_links() -> None:
    """Refuse, before anything changes, if a row points at no parent or at another org's."""
    conn = op.get_bind()
    problems = []
    for child, column, parent, _old, _new in LINKS:
        c = sa.table(child, sa.column(column, sa.Uuid()), sa.column("org_id", sa.String()))
        p = sa.table(parent, sa.column("id", sa.Uuid()), sa.column("org_id", sa.String()))
        join = c.outerjoin(p, p.c.id == c.c[column])
        linked = c.c[column].is_not(None)
        for label, bad in (("orphan", p.c.id.is_(None)), ("cross-org", p.c.org_id != c.c.org_id)):
            n = conn.execute(sa.select(sa.func.count()).select_from(join).where(linked, bad)).scalar_one()
            if n:
                problems.append(f"{child}.{column} {label}={n}")
    if problems:
        raise BadRows(f"cannot upgrade to 0010: {', '.join(problems)}. Nothing was changed.")


def upgrade() -> None:
    _check_links()
    for table, unique in PARENTS:
        with op.batch_alter_table(table) as batch:
            batch.create_unique_constraint(unique, ["id", "org_id"])
    for child, column, parent, old, new in LINKS:
        with op.batch_alter_table(child) as batch:
            batch.drop_constraint(old, type_="foreignkey")
            batch.create_foreign_key(new, parent, [column, "org_id"], ["id", "org_id"])

    with op.batch_alter_table("audit_log") as batch:
        batch.add_column(sa.Column("org_id", sa.String(64), nullable=True))
    op.create_index("ix_audit_log_org_id", "audit_log", ["org_id"])
    for line in backfill(op.get_bind()).lines():
        log.info(line)


def downgrade() -> None:
    """Loses nothing: `audit_log.org_id` can be derived again, and the old foreign keys are looser."""
    op.drop_index("ix_audit_log_org_id", table_name="audit_log")
    with op.batch_alter_table("audit_log") as batch:
        batch.drop_column("org_id")
    for child, column, parent, old, new in LINKS:
        with op.batch_alter_table(child) as batch:
            batch.drop_constraint(new, type_="foreignkey")
            batch.create_foreign_key(old, parent, [column], ["id"])
    for table, unique in PARENTS:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(unique, type_="unique")
