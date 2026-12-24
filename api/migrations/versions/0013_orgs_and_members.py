"""orgs and members: who a signed-in user may act for

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

# SELECT only, and only these rows. There is no policy for writing: the app role cannot, and
# `app.cli.create_org` runs as the owner.
POSTGRES = (
    "ALTER TABLE orgs ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE orgs FORCE ROW LEVEL SECURITY",
    "ALTER TABLE members ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE members FORCE ROW LEVEL SECURITY",
    "CREATE POLICY own_org ON orgs FOR SELECT"
    " USING (org_id = NULLIF(current_setting('app.org_id', true), ''))",
    "CREATE POLICY own_membership ON members FOR SELECT"
    " USING (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)",
    "REVOKE ALL ON orgs, members FROM inbox_app",
    "GRANT SELECT ON orgs, members TO inbox_app",
)


class DowngradeRefused(RuntimeError):
    """The downgrade would delete memberships."""


def upgrade() -> None:
    op.create_table(
        "orgs",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("org_id", name="pk_orgs"),
    )
    op.create_table(
        "members",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_members"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.org_id"], name="fk_members_org_id_orgs"),
        sa.CheckConstraint("role IN ('owner', 'reviewer')", name="role_valid"),
    )
    op.create_index("ix_members_org_id", "members", ["org_id"])
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    """Refuses, and changes nothing, while anyone is a member."""
    if op.get_bind().dialect.name == "postgresql":
        # So that the count sees every row whoever runs this. A refusal rolls this back too.
        op.execute("ALTER TABLE members DISABLE ROW LEVEL SECURITY")
    count = op.get_bind().execute(sa.text("SELECT count(*) FROM members")).scalar_one()
    if count:
        raise DowngradeRefused(f"cannot downgrade 0013: {count} members exist. Remove them first.")
    op.drop_index("ix_members_org_id", table_name="members")
    op.drop_table("members")
    op.drop_table("orgs")
