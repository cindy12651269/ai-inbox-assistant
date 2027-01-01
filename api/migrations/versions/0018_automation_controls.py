"""the org's pause, a contact's pause, and the channels a contact revoked

Revision ID: 0018
Revises: 0017
Create Date: 2027-01-01

`org_automation` has at most one row per org; no row means not paused. inbox_app may not delete one.
`contacts` gains its own pause (who and when are set exactly while it is paused) and `revoked`, the
channels taken back. Nothing is backfilled: what was revoked before this was never recorded.

The code before 0018 runs on this schema but does not know the pause: it would send. Restart every API
process and worker before relying on it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"
POSTGRES = (
    "ALTER TABLE org_automation ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE org_automation FORCE ROW LEVEL SECURITY",
    f"CREATE POLICY org_isolation ON org_automation USING ({BOUND}) WITH CHECK ({BOUND})",
    "REVOKE ALL ON org_automation FROM inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON org_automation TO inbox_app",
)
PAUSE = (
    "(paused AND paused_by IS NOT NULL AND paused_at IS NOT NULL)"
    " OR (NOT paused AND paused_by IS NULL AND paused_at IS NULL)"
)


class DowngradeRefused(RuntimeError):
    """The downgrade would let replies leave that someone stopped."""


def upgrade() -> None:
    op.create_table(
        "org_automation",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("changed_by", sa.String(255), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("org_id", name="pk_org_automation"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
    )
    json = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("paused_by", sa.String(255), nullable=True))
        batch.add_column(sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("revoked", json, nullable=False, server_default="[]"))
        batch.create_check_constraint("pause_complete", PAUSE)
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    """Refuses, and changes nothing, while an org or a contact is paused or a revocation is stored."""
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:  # so that the counts see every org; a refusal rolls this back
        op.execute("ALTER TABLE org_automation NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE contacts NO FORCE ROW LEVEL SECURITY")

    def count(query: str) -> int:
        return op.get_bind().execute(sa.text(f"SELECT count(*) FROM {query}")).scalar_one()

    orgs = count("org_automation WHERE paused")
    contacts = count("contacts WHERE paused OR CAST(revoked AS TEXT) <> '[]'")
    if orgs or contacts:
        raise DowngradeRefused(
            f"cannot downgrade 0018: {orgs} orgs are paused, and {contacts} contacts are paused or have"
            " revoked a channel. The code before it would ignore that."
        )
    if postgres:
        op.execute("ALTER TABLE contacts FORCE ROW LEVEL SECURITY")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_constraint("pause_complete", type_="check")
        for name in ("revoked", "paused_at", "paused_by", "paused"):
            batch.drop_column(name)
    op.drop_table("org_automation")
