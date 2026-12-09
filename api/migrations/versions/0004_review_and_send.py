"""review and send: draft review/send columns, status check, messages.rfc_message_id, contacts

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

# Frozen here on purpose: a migration must not change when the domain enum does.
STATUSES_0004 = (
    "pending",
    "approved",
    "edited",
    "rejected",
    "sending",
    "sent",
    "send_failed",
    "send_unknown",
)
# States the code before 0004 does not know. A downgrade with drafts in them is refused.
NEW_STATES = ("sending", "send_failed", "send_unknown")
STATUS_CHECK = "status IN (" + ", ".join(f"'{s}'" for s in STATUSES_0004) + ")"


class DowngradeRefused(RuntimeError):
    """Raised when a downgrade would lose or misrepresent send state."""


def upgrade() -> None:
    with op.batch_alter_table("messages") as batch:
        batch.add_column(sa.Column("rfc_message_id", sa.String(512), nullable=True))

    with op.batch_alter_table("drafts") as batch:
        batch.add_column(sa.Column("original_body", sa.Text(), nullable=True))
        batch.add_column(sa.Column("retrieved_passage_ids", JSONType, nullable=True))
        batch.add_column(sa.Column("version", sa.Integer(), server_default="1", nullable=False))
        batch.add_column(sa.Column("approved_body_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("approved_by", sa.String(255), nullable=True))
        batch.add_column(sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("flag_acks", JSONType, nullable=True))
        batch.add_column(sa.Column("rejection_reason", sa.String(1000), nullable=True))
        batch.add_column(sa.Column("outbound_message_id", sa.String(255), nullable=True))
        batch.add_column(sa.Column("send_claimed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("send_attempts", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("send_not_before", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("provider_message_id", sa.String(255), nullable=True))
        batch.add_column(sa.Column("send_error", sa.String(512), nullable=True))

    # Backfill: the original body is the current one (nothing could be edited before 0004), and
    # the retrieved passages are at least the cited ones (the only ones 0002 kept).
    bind = op.get_bind()
    drafts = sa.table(
        "drafts",
        sa.column("id", sa.Uuid()),
        sa.column("body", sa.Text()),
        sa.column("citations", JSONType),
        sa.column("original_body", sa.Text()),
        sa.column("retrieved_passage_ids", JSONType),
        sa.column("flag_acks", JSONType),
    )
    for row in bind.execute(sa.select(drafts.c.id, drafts.c.body, drafts.c.citations)).all():
        ids = [c["id"] for c in (row.citations or []) if isinstance(c, dict) and "id" in c]
        bind.execute(
            drafts.update()
            .where(drafts.c.id == row.id)
            .values(original_body=row.body, retrieved_passage_ids=ids, flag_acks=[])
        )

    with op.batch_alter_table("drafts") as batch:
        batch.alter_column("original_body", existing_type=sa.Text(), nullable=False)
        batch.alter_column("retrieved_passage_ids", existing_type=JSONType, nullable=False)
        batch.alter_column("flag_acks", existing_type=JSONType, nullable=False)
        batch.create_unique_constraint("uq_drafts_outbound_message_id", ["outbound_message_id"])
        batch.create_check_constraint("status_valid", STATUS_CHECK)
    op.create_index(
        "ix_drafts_org_status_created", "drafts", ["org_id", "status", "created_at", "id"], unique=False
    )

    op.create_table(
        "contacts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("email", sa.String(512), nullable=False),
        sa.Column("timezone", sa.String(64), server_default="UTC", nullable=False),
        sa.Column("consents", JSONType, nullable=False),
        sa.Column("opted_out", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contacts"),
        sa.UniqueConstraint("org_id", "email", name="uq_contacts_org_email"),
    )
    op.create_index("ix_contacts_org_id", "contacts", ["org_id"])


def downgrade() -> None:
    """Refuses, and changes nothing, if any draft is in a state the pre-0004 code does not know.

    Remapping `sending` / `send_unknown` to `approved` would let the old code send a message that
    may already have left; remapping `send_failed` would hide a failure. Resolve those drafts
    first (send, reconcile or resolve-send), then downgrade.
    """
    bind = op.get_bind()
    drafts = sa.table("drafts", sa.column("status", sa.String()))
    stuck = bind.execute(
        sa.select(drafts.c.status, sa.func.count())
        .where(drafts.c.status.in_(NEW_STATES))
        .group_by(drafts.c.status)
    ).all()
    if stuck:
        counts = ", ".join(f"{status}={n}" for status, n in sorted(stuck))
        raise DowngradeRefused(
            f"cannot downgrade 0004: drafts in states the old schema does not allow ({counts}). "
            "Resolve them first (reconcile / resolve-send); they are never remapped silently."
        )

    op.drop_index("ix_contacts_org_id", table_name="contacts")
    op.drop_table("contacts")
    op.drop_index("ix_drafts_org_status_created", table_name="drafts")
    with op.batch_alter_table("drafts") as batch:
        batch.drop_constraint("status_valid", type_="check")
        batch.drop_constraint("uq_drafts_outbound_message_id", type_="unique")
        for col in (
            "send_error",
            "provider_message_id",
            "sent_at",
            "send_not_before",
            "send_attempts",
            "send_claimed_at",
            "outbound_message_id",
            "rejection_reason",
            "flag_acks",
            "approved_at",
            "approved_by",
            "approved_body_hash",
            "version",
            "retrieved_passage_ids",
            "original_body",
        ):
            batch.drop_column(col)
    with op.batch_alter_table("messages") as batch:
        batch.drop_column("rfc_message_id")
