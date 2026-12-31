"""contacts: name, phone and last interaction, for the CSV import

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-31

Three nullable columns, all personal data. Nothing is backfilled. A phone number is not unique:
people share numbers. The table keeps its grants and its row level security policy, which are for
whole rows. The code before 0017 runs on this schema: it ignores the columns.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

COLUMNS = (
    ("name", sa.String(200)),
    ("phone", sa.String(16)),
    ("last_interaction_on", sa.Date()),
)
# E.164: "+" and 8 to 15 digits. The import checks the digits.
PHONE = "substr(phone, 1, 1) = '+' AND length(phone) BETWEEN 9 AND 16"


class DowngradeRefused(RuntimeError):
    """The downgrade would drop what people imported."""


def upgrade() -> None:
    with op.batch_alter_table("contacts") as batch:
        for name, kind in COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))
        batch.create_check_constraint("phone_e164", PHONE)


def downgrade() -> None:
    """Refuses, and changes nothing, while any contact has a value in one of the columns."""
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:  # so that the count sees every org; a refusal rolls this back
        op.execute("ALTER TABLE contacts NO FORCE ROW LEVEL SECURITY")
    held = " OR ".join(f"{name} IS NOT NULL" for name, _ in COLUMNS)
    count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM contacts WHERE {held}")).scalar_one()
    if count:
        raise DowngradeRefused(
            f"cannot downgrade 0017: {count} contacts have a name, phone or last interaction."
            " Export or clear them first."
        )
    if postgres:
        op.execute("ALTER TABLE contacts FORCE ROW LEVEL SECURITY")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_constraint("phone_e164", type_="check")
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
