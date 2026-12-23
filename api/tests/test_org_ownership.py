"""Migration 0010 (ADR 0025): `audit_log.org_id` and its backfill, and foreign keys that cannot
cross orgs. Every test runs on SQLite, and on Postgres when TEST_DATABASE_URL is set."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

import pytest

pytest.importorskip("alembic")

import sqlalchemy as sa  # noqa: E402
from alembic import command  # noqa: E402

from app.db.audit import record  # noqa: E402
from app.db.audit_backfill import backfill  # noqa: E402
from app.db.models import Document, DraftRecord, Extraction, Message, MessageAttachment, Task  # noqa: E402
from app.db.session import make_sessionmaker  # noqa: E402
from tests.pg import URL, drop_everything, empty_database, needs_postgres  # noqa: E402
from tests.test_migrations import _config  # noqa: E402

NOW = datetime(2026, 12, 23, tzinfo=UTC)
AUDIT = sa.table(
    "audit_log",
    sa.column("id", sa.Uuid()),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("actor", sa.String()),
    sa.column("action", sa.String()),
    sa.column("entity", sa.String()),
    sa.column("payload", sa.JSON()),
    sa.column("org_id", sa.String()),
)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def db(request, tmp_path):
    """(engine at revision 0009, alembic config)."""
    if request.param == "postgres":
        engine, url = empty_database(), URL
    else:
        url = f"sqlite:///{tmp_path / 'o.db'}"
        engine = sa.create_engine(url)
    cfg = _config(url.replace("%", "%%"))
    command.upgrade(cfg, "0009")
    yield engine, cfg
    if request.param == "postgres":
        drop_everything(engine)
    engine.dispose()


def _message(conn, org: str) -> uuid.UUID:
    mid = uuid.uuid4()
    conn.execute(
        Message.__table__.insert().values(
            id=mid,
            org_id=org,
            provider="fake",
            provider_id=str(mid),
            thread_id="t",
            sender="a@example.com",
            subject="s",
            body="b",
            received_at=NOW,
        )
    )
    return mid


def _draft(conn, org: str, message_id: uuid.UUID) -> uuid.UUID:
    did = uuid.uuid4()
    conn.execute(
        DraftRecord.__table__.insert().values(
            id=did,
            org_id=org,
            message_id=message_id,
            status="pending",
            body="b",
            original_body="b",
            category="other",
            category_confidence=1.0,
            urgency="low",
            auto_send_allowed=False,
            model="m",
        )
    )
    return did


def _document(conn, org: str) -> uuid.UUID:
    did = uuid.uuid4()
    conn.execute(
        Document.__table__.insert().values(
            id=did, org_id=org, sha256=did.hex, content_type="application/pdf", size_bytes=1, content=b"x"
        )
    )
    return did


def _attachment(conn, org: str, message_id: uuid.UUID, document_id: uuid.UUID) -> None:
    conn.execute(
        MessageAttachment.__table__.insert().values(
            org_id=org, message_id=message_id, document_id=document_id, filename="a.pdf"
        )
    )


def _extraction(conn, org: str, document_id: uuid.UUID) -> None:
    conn.execute(
        Extraction.__table__.insert().values(
            org_id=org, document_id=document_id, status="validated", doc_type="invoice", ocr_engine="f"
        )
    )


def _task(conn, org: str, message_id: uuid.UUID | None) -> None:
    conn.execute(
        Task.__table__.insert().values(
            org_id=org, message_id=message_id, kind="todo", title="t", created_by="r"
        )
    )


def _audit(conn, action: str, entity: str, payload: dict | None = None) -> None:
    conn.execute(
        AUDIT.insert().values(
            id=uuid.uuid4(), created_at=NOW, actor="a", action=action, entity=entity, payload=payload or {}
        )
    )


def _orgs(engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(sa.select(AUDIT.c.action, AUDIT.c.org_id))
        return {action: org for action, org in rows}


def _revision(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()


def test_backfill_uses_the_payload_then_the_entity_and_reports_the_rest(db, caplog):
    engine, cfg = db
    with engine.begin() as conn:
        message = _message(conn, "acme")
        draft = _draft(conn, "acme", message)
        document = _document(conn, "globex")
        _audit(conn, "from.payload", "eval:x", {"org_id": "initech"})
        _audit(conn, "from.org", "org:hooli")
        _audit(conn, "from.message", f"message:{message}")
        _audit(conn, "from.draft", f"draft:{draft}")
        _audit(conn, "from.document", f"document:{document}")
        _audit(conn, "gone", f"message:{uuid.uuid4()}")
        _audit(conn, "bad.payload", "eval:y", {"org_id": "x" * 65})
        _audit(conn, "demo.reserve", "demo:usage")
        _audit(conn, "demo.purge", "demo:purge")

    with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"):
        command.upgrade(cfg, "0010")

    assert _orgs(engine) == {
        "from.payload": "initech",
        "from.org": "hooli",
        "from.message": "acme",
        "from.draft": "acme",
        "from.document": "globex",
        "gone": None,
        "bad.payload": None,
        "demo.reserve": None,
        "demo.purge": None,
    }
    assert "system actions: demo.purge=1, demo.reserve=1" in caplog.text
    assert "UNRESOLVED: bad.payload=1, gone=1" in caplog.text
    with engine.begin() as conn:  # running it again changes nothing
        again = backfill(conn)
    assert again.unresolved == {"bad.payload": 1, "gone": 1}


@pytest.mark.parametrize(
    "problem, expected",
    [
        ("cross-org draft", "drafts.message_id cross-org=1"),
        ("cross-org task", "tasks.message_id cross-org=1"),
        ("cross-org attachment", "message_attachments.document_id cross-org=1"),
        ("cross-org extraction", "extractions.document_id cross-org=1"),
        ("orphan draft", "drafts.message_id orphan=1"),
    ],
)
def test_bad_rows_abort_the_upgrade_and_change_nothing(db, problem, expected):
    engine, cfg = db
    if problem == "orphan draft" and engine.dialect.name == "postgresql":
        pytest.skip("the old foreign key already refuses an orphan")
    with engine.begin() as conn:
        message = _message(conn, "acme")
        document = _document(conn, "globex")
        if problem == "cross-org draft":
            _draft(conn, "globex", message)
        elif problem == "cross-org task":
            _task(conn, "globex", message)
        elif problem == "cross-org attachment":
            _attachment(conn, "acme", message, document)
        elif problem == "cross-org extraction":
            _extraction(conn, "acme", document)
        else:
            _draft(conn, "acme", uuid.uuid4())

    with pytest.raises(RuntimeError, match=expected) as refused:
        command.upgrade(cfg, "0010")

    assert str(message) not in str(refused.value) and "acme" not in str(refused.value)  # counts only
    assert _revision(engine) == "0009"
    assert "org_id" not in {c["name"] for c in sa.inspect(engine).get_columns("audit_log")}


def test_a_task_without_a_message_is_allowed_and_downgrade_keeps_the_rows(db):
    engine, cfg = db
    with engine.begin() as conn:
        _task(conn, "acme", None)
        _draft(conn, "acme", _message(conn, "acme"))
    command.upgrade(cfg, "0010")
    command.downgrade(cfg, "0009")
    assert "org_id" not in {c["name"] for c in sa.inspect(engine).get_columns("audit_log")}
    command.upgrade(cfg, "0010")
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT count(*) FROM drafts")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT count(*) FROM tasks")).scalar_one() == 1


@needs_postgres
def test_postgres_refuses_a_link_to_another_orgs_row():
    engine = empty_database()
    command.upgrade(_config(URL.replace("%", "%%")), "head")
    try:
        with engine.begin() as conn:
            message, document = _message(conn, "acme"), _document(conn, "acme")
            foreign = _message(conn, "globex")
        for insert in (
            lambda c: _draft(c, "globex", message),
            lambda c: _task(c, "globex", message),
            lambda c: _attachment(c, "globex", foreign, document),
            lambda c: _attachment(c, "acme", foreign, document),
            lambda c: _extraction(c, "globex", document),
        ):
            with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
                insert(conn)
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.mark.parametrize("refs, org", [({"org_id": "acme"}, "acme"), ({"tokens": 1}, None), (None, None)])
def test_record_takes_the_org_from_refs(engine, refs, org):
    with make_sessionmaker(engine)() as session:
        row = record(session, actor="a", action="x", entity="y", refs=refs)
        session.commit()
        assert row.org_id == org
