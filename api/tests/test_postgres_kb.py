"""The knowledge-base migration and constraints on real Postgres with pgvector."""

from __future__ import annotations

import threading
import uuid

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.db.base import Base
from app.db.models import KbChunk, KbDocument
from app.services import kb
from tests.conftest import new_session
from tests.pg import URL, drop_everything, empty_database, needs_postgres
from tests.test_kb import FixedEmbedder
from tests.test_migrations import _config

pytestmark = needs_postgres

KB_TABLES = {"kb_documents", "kb_chunks"}
FTS_INDEX = "ix_kb_chunks_text_fts"


@pytest.fixture(autouse=True)
def _allow_local_db(monkeypatch):
    """The suite blocks all sockets; this module talks to the local test database on purpose."""
    monkeypatch.undo()


@pytest.fixture
def migrated():
    """A database built by the migrations, not by `create_all`."""
    engine = empty_database()
    cfg = _config(URL)
    command.upgrade(cfg, "head")
    yield engine, cfg
    drop_everything(engine)
    engine.dispose()


def _has(engine, what: str, name: str) -> bool:
    catalog = {"index": ("pg_indexes", "indexname"), "extension": ("pg_extension", "extname")}[what]
    with engine.connect() as conn:
        query = text(f"SELECT count(*) FROM {catalog[0]} WHERE {catalog[1]} = :name")
        return conn.execute(query, {"name": name}).scalar_one() == 1


def _drift(engine) -> list:
    def not_the_expression_index(obj, name, type_, reflected, compare_to):
        return name != FTS_INDEX  # written in the migration only: it cannot live on SQLite

    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"include_object": not_the_expression_index})
        return compare_metadata(context, Base.metadata)


def test_migration_goes_up_down_and_up_again(migrated):
    engine, cfg = migrated
    assert KB_TABLES <= set(inspect(engine).get_table_names())
    assert _has(engine, "extension", "vector") and _has(engine, "index", FTS_INDEX)
    assert _drift(engine) == []

    command.downgrade(cfg, "0005")
    tables = set(inspect(engine).get_table_names())
    assert not KB_TABLES & tables and {"documents", "extractions", "drafts"} <= tables
    assert not _has(engine, "index", FTS_INDEX) and _has(engine, "extension", "vector")

    command.upgrade(cfg, "head")
    assert _drift(engine) == [] and _has(engine, "index", FTS_INDEX)
    command.downgrade(cfg, "base")
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    command.upgrade(cfg, "head")
    assert KB_TABLES <= set(inspect(engine).get_table_names())


def test_a_chunk_cannot_sit_under_another_orgs_document(migrated):
    engine, _ = migrated
    with new_session(engine) as s:
        document = KbDocument(org_id="acme", source="faq.md", sha256="0" * 64)
        s.add(document)
        s.commit()
        s.add(
            KbChunk(
                org_id="globex",
                document_id=document.id,
                position=0,
                text="x",
                embedding=[1.0],
                embedding_model="m",
            )
        )
        with pytest.raises(IntegrityError, match="fk_kb_chunks_document_org"):
            s.commit()


def test_vectors_of_two_sizes_are_stored_and_replaced(migrated):
    engine, _ = migrated
    with new_session(engine) as s:
        for org, model, size in (("acme", "small", 3), ("globex", "large", 5)):
            embedder = FixedEmbedder(model, size)
            assert kb.ingest(s, embedder, org_id=org, source="faq.md", content=b"Hi").outcome == "created"
        replaced = kb.ingest(s, FixedEmbedder("large", 5), org_id="acme", source="faq.md", content=b"Hi")
        assert replaced.outcome == "replaced"
        rows = s.execute(
            select(KbChunk.org_id, KbChunk.embedding_model, KbChunk.embedding).order_by(KbChunk.org_id)
        ).all()
        assert [(o, m, len(v)) for o, m, v in rows] == [("acme", "large", 5), ("globex", "large", 5)]
        assert kb.delete_document(s, org_id="acme", source="faq.md") == 1
        assert s.scalars(select(KbDocument.org_id)).all() == ["globex"]
        assert isinstance(s.scalars(select(KbDocument.id)).one(), uuid.UUID)


def _race(engine, *contents):
    """Each thread has passed the first check before any of them writes."""
    barrier = threading.Barrier(len(contents), timeout=10)
    outcomes, errors = [], []

    def run(content):
        try:
            with new_session(engine) as s:
                embedder = FixedEmbedder(on_call=barrier.wait)
                outcomes.append(
                    kb.ingest(s, embedder, org_id="acme", source="faq.md", content=content).outcome
                )
        except kb.KbConflict:
            outcomes.append("conflict")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(c,)) for c in contents]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    with new_session(engine) as s:
        assert len(s.scalars(select(KbDocument.id)).all()) == 1
        texts = s.scalars(select(KbChunk.text).order_by(KbChunk.position)).all()
    return sorted(outcomes), texts


@pytest.mark.parametrize("round_", range(5))
def test_concurrent_ingests_leave_one_whole_document(migrated, round_):
    engine, _ = migrated
    many, few = b"\n\n".join([b"a " * 500] * 3), b"b " * 500
    wholes = (["a " * 499 + "a"] * 3, ["b " * 499 + "b"])

    # First time: one creates it; the other replaces it or is told to run again.
    outcomes, texts = _race(engine, many, few)
    assert outcomes in (["created", "replaced"], ["conflict", "created"])
    assert texts in wholes

    # Replacing: the row lock serialises them, so both succeed and nothing is mixed.
    outcomes, texts = _race(engine, many + b" x", few + b" y")
    assert outcomes == ["replaced", "replaced"]
    assert len(texts) in (1, 3) and len({t[0] for t in texts}) == 1
