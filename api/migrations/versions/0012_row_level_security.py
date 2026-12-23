"""row level security on every table that belongs to an org

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-23
"""

from __future__ import annotations

import logging

from alembic import op

from app.db.audit_backfill import backfill

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

# Frozen here on purpose. `demo_sessions` and `demo_usage` belong to no org (ADR 0025).
TABLES = (
    "messages",
    "drafts",
    "contacts",
    "contact_memories",
    "tasks",
    "documents",
    "message_attachments",
    "extractions",
    "kb_documents",
    "kb_chunks",
)
# Unset and empty both become NULL, which equals nothing: no org, no rows.
BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"

AUDIT_POLICIES = {
    "audit_select": f"FOR SELECT USING ({BOUND})",
    # NULL: the system rows (demo limits and expiry).
    "audit_insert": f"FOR INSERT WITH CHECK (org_id IS NULL OR {BOUND})",
    # Only the demo's expiry deletes, and only for a visitor whose session is over.
    "audit_delete": (
        f"FOR DELETE USING ({BOUND} AND EXISTS (SELECT 1 FROM demo_sessions s"
        " WHERE s.org_id = audit_log.org_id AND s.expires_at <= now()))"
    ),
}


def _policies() -> list[tuple[str, str, str]]:
    """(table, policy name, definition)."""
    own = f"USING ({BOUND}) WITH CHECK ({BOUND})"
    return [(table, "org_isolation", own) for table in TABLES] + [
        ("audit_log", name, definition) for name, definition in AUDIT_POLICIES.items()
    ]


def upgrade() -> None:
    # Before the policies: rows written since 0010 by older instances have no org yet.
    for line in backfill(op.get_bind()).lines():
        log.info(line)
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in (*TABLES, "audit_log"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for table, name, definition in _policies():
        op.execute(f"CREATE POLICY {name} ON {table} {definition}")


def downgrade() -> None:
    """Drops the policies and switches RLS off. No data changes."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, name, _ in _policies():
        op.execute(f"DROP POLICY {name} ON {table}")
    for table in (*TABLES, "audit_log"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
