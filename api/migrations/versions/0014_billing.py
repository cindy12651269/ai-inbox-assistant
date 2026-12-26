"""billing: usage, subscriptions, Stripe events, and an org for a new user

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

TABLES = ("usage", "subscriptions", "stripe_events")
BOUND = "org_id = NULLIF(current_setting('app.org_id', true), '')"

# The one way the app's role can make an org: for the signed-in user, with a new id, as its owner.
# SECURITY DEFINER runs it as the migration's role. Every name is qualified and pg_temp is last, so
# that nothing a caller creates can stand in for it. The id has letters only: an id with digits can
# look like a phone number to the audit log, which then refuses it.
CREATE_OWN_ORG = """
CREATE FUNCTION public.create_own_org(org_name text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    caller uuid := NULLIF(pg_catalog.current_setting('app.user_id', true), '')::pg_catalog.uuid;
    clean text := pg_catalog.btrim(org_name, E' \\t\\r\\n');
    new_org text;
BEGIN
    IF caller IS NULL THEN
        RAISE EXCEPTION 'create_own_org: no signed-in user' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF clean IS NULL OR pg_catalog.char_length(clean) NOT BETWEEN 1 AND 200 THEN
        RAISE EXCEPTION 'create_own_org: the name must be 1 to 200 characters'
            USING ERRCODE = 'check_violation';
    END IF;
    new_org := 'org-' || pg_catalog.translate(
        pg_catalog.replace(pg_catalog.gen_random_uuid()::pg_catalog.text, '-', ''),
        '0123456789', 'ghijklmnop');
    INSERT INTO public.orgs (org_id, name, created_at) VALUES (new_org, clean, pg_catalog.now());
    -- A user who is a member already fails here on the primary key, and the org goes with it.
    INSERT INTO public.members (user_id, org_id, role, created_at)
        VALUES (caller, new_org, 'owner', pg_catalog.now());
    RETURN new_org;
END
$$
"""

POSTGRES = (
    *(
        statement
        for table in TABLES
        for statement in (
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY org_isolation ON {table} USING ({BOUND}) WITH CHECK ({BOUND})",
            f"REVOKE ALL ON {table} FROM inbox_app",
        )
    ),
    "GRANT SELECT, INSERT ON usage, stripe_events TO inbox_app",
    "GRANT SELECT, INSERT, UPDATE ON subscriptions TO inbox_app",
    # RLS is forced, so the function's owner needs a policy to insert, unless it bypasses RLS.
    # CURRENT_USER is stored as the role running this migration, whatever it is called here.
    "CREATE POLICY owner_insert ON orgs FOR INSERT TO CURRENT_USER WITH CHECK (true)",
    "CREATE POLICY owner_insert ON members FOR INSERT TO CURRENT_USER WITH CHECK (true)",
    CREATE_OWN_ORG,
    "REVOKE ALL ON FUNCTION public.create_own_org(text) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION public.create_own_org(text) TO inbox_app",
)


class DowngradeRefused(RuntimeError):
    """The downgrade would delete billing records."""


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def upgrade() -> None:
    op.create_table(
        "usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="pk_usage"),
        sa.UniqueConstraint("org_id", "message_id", name="uq_usage_org_message"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.org_id"], name="fk_usage_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["message_id", "org_id"], ["messages.id", "messages.org_id"], name="fk_usage_message_org"
        ),
        sa.CheckConstraint("length(period) = 7", name="period_length"),
    )
    op.create_index("ix_usage_org_period", "usage", ["org_id", "period"])
    op.create_table(
        "subscriptions",
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("stripe_customer_id", sa.String(255)),
        sa.Column("stripe_subscription_id", sa.String(255)),
        sa.Column("checkout_session_id", sa.String(255)),
        sa.Column("status", sa.String(32), nullable=False, server_default="none"),
        sa.Column("retrieved_at", sa.DateTime(timezone=True)),
        _created_at(),
        sa.PrimaryKeyConstraint("org_id", name="pk_subscriptions"),
        sa.UniqueConstraint("stripe_customer_id", name="uq_subscriptions_stripe_customer_id"),
        sa.UniqueConstraint("stripe_subscription_id", name="uq_subscriptions_stripe_subscription_id"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.org_id"], name="fk_subscriptions_org_id_orgs"),
    )
    op.create_table(
        "stripe_events",
        sa.Column("event_id", sa.String(255), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(64), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("event_id", name="pk_stripe_events"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.org_id"], name="fk_stripe_events_org_id_orgs"),
    )
    op.create_index("ix_stripe_events_org_id", "stripe_events", ["org_id"])
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES:
            op.execute(statement)


def downgrade() -> None:
    """Refuses, and changes nothing, while there is a subscription or a usage row: dropping usage
    would give every org its cap again."""
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:
        # So that the counts see every row whoever runs this. A refusal rolls this back too.
        for table in ("usage", "subscriptions"):
            op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    counts = {
        table: op.get_bind().execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        for table in ("subscriptions", "usage")
    }
    if any(counts.values()):
        found = ", ".join(f"{count} {table} rows" for table, count in counts.items())
        raise DowngradeRefused(f"cannot downgrade 0014: {found} exist. Remove them first.")
    if postgres:
        op.execute("DROP FUNCTION public.create_own_org(text)")
        op.execute("DROP POLICY owner_insert ON members")
        op.execute("DROP POLICY owner_insert ON orgs")
    for table in reversed(TABLES):
        op.drop_table(table)
