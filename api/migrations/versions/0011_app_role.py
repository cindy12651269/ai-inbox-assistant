"""the app's own database role, inbox_app, and what it may do

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# No password here, ever: an operator gives the role LOGIN and a password (docs/deploy.md). A role
# that already exists is left as it is. Roles belong to the whole server, so the exception covers
# two databases creating it at once.
CREATE_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'inbox_app') THEN
        CREATE ROLE inbox_app NOLOGIN;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN
    NULL;
END
$$
"""

GRANTS = (
    "GRANT USAGE ON SCHEMA public TO inbox_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON"
    " messages, drafts, contacts, contact_memories, tasks, documents, message_attachments,"
    " extractions, kb_documents, kb_chunks, demo_sessions, demo_usage"
    " TO inbox_app",
    # No UPDATE: an audit row is never rewritten. DELETE is for the demo's expiry (ADR 0015).
    "GRANT SELECT, INSERT, DELETE ON audit_log TO inbox_app",
    # Tables this owner creates later start read-only: each migration grants any write it needs.
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO inbox_app",
)

REVOKES = (
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM inbox_app",
    "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM inbox_app",
    "REVOKE USAGE ON SCHEMA public FROM inbox_app",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(CREATE_ROLE)
    for statement in GRANTS:
        op.execute(statement)


def downgrade() -> None:
    """Takes the grants away. The role stays: it has a password and may be in use elsewhere. An
    app still connecting as it stops working, so point DATABASE_URL at the owner first."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for statement in REVOKES:
        op.execute(statement)
