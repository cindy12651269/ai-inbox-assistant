"""knowledge base: documents and their embedded chunks

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# No fixed dimension, so that models of different sizes can be compared. JSON on SQLite (tests).
EmbeddingType = sa.JSON().with_variant(Vector(), "postgresql")


def _postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _postgres():
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "kb_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_documents"),
        sa.UniqueConstraint("org_id", "source", name="uq_kb_documents_org_source"),
        sa.UniqueConstraint("id", "org_id", name="uq_kb_documents_id_org"),
    )
    op.create_index("ix_kb_documents_org_id", "kb_documents", ["org_id"])
    op.create_table(
        "kb_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", EmbeddingType, nullable=False),
        sa.Column("embedding_model", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_chunks"),
        # Both columns: the database refuses a chunk under another org's document.
        sa.ForeignKeyConstraint(
            ["document_id", "org_id"],
            ["kb_documents.id", "kb_documents.org_id"],
            name="fk_kb_chunks_document_org",
        ),
        sa.UniqueConstraint("document_id", "position", name="uq_kb_chunks_document_position"),
    )
    op.create_index("ix_kb_chunks_org_id", "kb_chunks", ["org_id"])
    if _postgres():
        op.execute("CREATE INDEX ix_kb_chunks_text_fts ON kb_chunks USING gin (to_tsvector('english', text))")


def downgrade() -> None:
    """Drops the knowledge base; ingesting the files again restores it. The `vector` extension
    stays, because other objects may use it."""
    op.drop_table("kb_chunks")
    op.drop_table("kb_documents")
