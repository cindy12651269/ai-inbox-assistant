"""Alembic migrations: no drift from the models, every revision round-trips, 0004 backfills and
refuses to downgrade over send state the old schema does not allow."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("alembic")

from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app.db import models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402

API_DIR = Path(__file__).resolve().parent.parent
TABLES = {
    "usage",
    "subscriptions",
    "stripe_events",
    "messages",
    "audit_log",
    "drafts",
    "contacts",
    "documents",
    "message_attachments",
    "extractions",
    "kb_documents",
    "kb_chunks",
    "demo_sessions",
    "demo_usage",
    "contact_memories",
    "tasks",
    "orgs",
    "members",
    "triage_steps",
    "org_automation",
    "send_workers",
    "extraction_deliveries",
    "crm_syncs",
    "notice_settings",
    "notices",
    "invoices",
}


def _config(url: str) -> Config:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def _revisions(cfg: Config) -> list[tuple[str, str]]:
    """(revision, down_revision or 'base'), oldest first."""
    script = ScriptDirectory.from_config(cfg)
    revs = list(reversed(list(script.walk_revisions())))
    return [(r.revision, r.down_revision or "base") for r in revs]


def _schema(engine) -> dict:
    insp = inspect(engine)
    return {t: sorted(c["name"] for c in insp.get_columns(t)) for t in sorted(insp.get_table_names())}


def test_upgrade_matches_models_and_downgrades(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    assert TABLES <= set(inspect(engine).get_table_names())

    command.downgrade(cfg, "base")
    assert not TABLES & set(inspect(engine).get_table_names())
    engine.dispose()


def test_every_revision_round_trips(tmp_path):
    url = f"sqlite:///{tmp_path / 'r.db'}"
    cfg = _config(url)
    engine = create_engine(url)
    for rev, down in _revisions(cfg):
        command.upgrade(cfg, rev)
        after_up = _schema(engine)
        command.downgrade(cfg, down)
        command.upgrade(cfg, rev)
        assert _schema(engine) == after_up, rev
    engine.dispose()


def _seed_0003(engine) -> uuid.UUID:
    mid, did = uuid.uuid4(), uuid.uuid4()
    now = datetime(2026, 12, 7, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO messages (id, org_id, provider, provider_id, thread_id, sender, subject, body,"
                " received_at, source, created_at, triage_status) VALUES (:id, 'acme', 'fake', 'p1', 't1',"
                " 'a@example.com', 's', 'b', :now, 'email', :now, 'drafted')"
            ),
            {"id": mid.hex, "now": now.isoformat(" ")},
        )
        conn.execute(
            text(
                "INSERT INTO drafts (id, org_id, message_id, status, body, category, category_confidence,"
                " urgency, citations, guardrail_flags, guardrail_reasons, auto_send_allowed, model,"
                " created_at) VALUES (:id, 'acme', :mid, 'pending', 'Hello there', 'other', 0.9, 'low',"
                " :cit, '[]', '[]', 1, 'm', :now)"
            ),
            {
                "id": did.hex,
                "mid": mid.hex,
                "now": now.isoformat(" "),
                "cit": '[{"id": "kb-1", "source": "faq"}]',
            },
        )
    return did


def test_0004_backfills_existing_drafts(tmp_path):
    url = f"sqlite:///{tmp_path / 'b.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    did = _seed_0003(engine)
    command.upgrade(cfg, "0004")
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT original_body, retrieved_passage_ids, version, flag_acks, send_attempts"
                " FROM drafts WHERE id = :id"
            ),
            {"id": did.hex},
        ).one()
    assert row.original_body == "Hello there"
    assert row.retrieved_passage_ids == '["kb-1"]' and row.flag_acks == "[]"
    assert (row.version, row.send_attempts) == (1, 0)
    engine.dispose()


def test_status_check_constraint_rejects_unknown_states(tmp_path):
    url = f"sqlite:///{tmp_path / 'c.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    did = _seed_0003(engine)
    command.upgrade(cfg, "head")
    with pytest.raises(Exception, match="(?i)check"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE drafts SET status = 'bogus' WHERE id = :id"), {"id": did.hex})
    engine.dispose()


@pytest.mark.parametrize("state", ["sending", "send_failed", "send_unknown"])
def test_0004_downgrade_refuses_new_send_states_and_changes_nothing(tmp_path, state):
    url = f"sqlite:///{tmp_path / 'd.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    did = _seed_0003(engine)
    command.upgrade(cfg, "0004")
    with engine.begin() as conn:
        conn.execute(text("UPDATE drafts SET status = :s WHERE id = :id"), {"s": state, "id": did.hex})
    before = _schema(engine)

    with pytest.raises(RuntimeError, match=f"cannot downgrade 0004.*{state}=1"):
        command.downgrade(cfg, "0003")

    assert _schema(engine) == before  # nothing dropped
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM drafts")).scalar_one() == state  # never remapped
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "0004"
    engine.dispose()


def test_0004_downgrade_allowed_once_send_state_is_settled(tmp_path):
    url = f"sqlite:///{tmp_path / 'e.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    did = _seed_0003(engine)
    command.upgrade(cfg, "0004")
    with engine.begin() as conn:
        conn.execute(text("UPDATE drafts SET status = 'sent' WHERE id = :id"), {"id": did.hex})
    command.downgrade(cfg, "0003")
    assert "contacts" not in inspect(engine).get_table_names()
    engine.dispose()


def test_0005_downgrade_drops_stored_files_and_keeps_messages_and_drafts(tmp_path):
    url = f"sqlite:///{tmp_path / 'f.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    _seed_0003(engine)
    command.upgrade(cfg, "0005")
    doc, now = uuid.uuid4().hex, "2026-12-10 00:00:00"
    with engine.begin() as conn:
        mid = conn.execute(text("SELECT id FROM messages")).scalar_one()
        conn.execute(
            text(
                "INSERT INTO documents (id, org_id, sha256, content_type, size_bytes, content, created_at)"
                " VALUES (:d, 'acme', 'abc', 'application/pdf', 4, x'25504446', :now)"
            ),
            {"d": doc, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO message_attachments (id, org_id, message_id, document_id, filename, created_at)"
                " VALUES (:i, 'acme', :m, :d, 'a.pdf', :now)"
            ),
            {"i": uuid.uuid4().hex, "m": mid, "d": doc, "now": now},
        )
        insert_extraction = text(
            "INSERT INTO extractions (id, org_id, document_id, status, doc_type, fields, original_fields,"
            " issues, ocr_engine, created_at)"
            " VALUES (:i, 'acme', :d, :status, 'invoice', '[]', '[]', '[]', 'fake 1', :now)"
        )
        values = {"i": uuid.uuid4().hex, "d": doc, "now": now}
        conn.execute(insert_extraction, {**values, "status": "corrected"})
    with pytest.raises(Exception, match="(?i)check"), engine.begin() as conn:
        conn.execute(text("UPDATE extractions SET status = 'bogus'"))

    command.downgrade(cfg, "0004")  # unlike 0004, never refuses (ADR 0008)
    assert not {"documents", "message_attachments", "extractions"} & set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM messages")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM drafts")).scalar_one() == 1

    command.upgrade(cfg, "0005")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar_one() == 0
    engine.dispose()


def test_0008_downgrade_refuses_while_memories_exist_and_changes_nothing(tmp_path):
    url = f"sqlite:///{tmp_path / 'mem.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0008")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO contact_memories (id, org_id, contact_key, text, source, created_by, created_at,"
                " updated_at, version) VALUES (:i, 'acme', 'k', 'Prefers calls', 'manual', 'reviewer:r1',"
                " '2026-12-17 00:00:00', '2026-12-17 00:00:00', 1)"
            ),
            {"i": uuid.uuid4().hex},
        )
    with pytest.raises(Exception, match="0008: 1 contact memories"):
        command.downgrade(cfg, "0007")
    assert "contact_memories" in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM contact_memories"))
    command.downgrade(cfg, "0007")
    assert "contact_memories" not in inspect(engine).get_table_names()
    engine.dispose()


def _seed_task(engine, org="acme") -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tasks (id, org_id, kind, status, title, urgency, created_by, created_at,"
                " updated_at, version) VALUES (:id, :org, 'todo', 'open', 'Call back', 'normal', 'r',"
                " :now, :now, 1)"
            ),
            {"id": uuid.uuid4().hex, "org": org, "now": datetime.now(UTC).isoformat(" ")},
        )


def test_0009_round_trips_when_empty(tmp_path):
    url = f"sqlite:///{tmp_path / 't.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0008")
    engine = create_engine(url)
    assert "tasks" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "0009")
    insp = inspect(engine)
    assert {c["name"] for c in insp.get_columns("tasks")} >= {
        "org_id",
        "version",
        "dedupe_key",
        "notified_at",
    }
    command.downgrade(cfg, "0008")
    assert "tasks" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "0009")  # and up again
    assert "tasks" in inspect(engine).get_table_names()
    engine.dispose()


def test_0009_constraints_reject_bad_rows(tmp_path):
    url = f"sqlite:///{tmp_path / 'k.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    _seed_task(engine)
    for column, value in (("kind", "bogus"), ("status", "bogus"), ("urgency", "asap"), ("title", "")):
        with pytest.raises(Exception, match="(?i)check"):
            with engine.begin() as conn:
                conn.execute(text(f"UPDATE tasks SET {column} = :v"), {"v": value})
    engine.dispose()


def test_0009_downgrade_refuses_while_tasks_exist_and_changes_nothing(tmp_path):
    url = f"sqlite:///{tmp_path / 'r.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0009")
    engine = create_engine(url)
    _seed_task(engine)
    before = _schema(engine)

    with pytest.raises(RuntimeError, match="cannot downgrade 0009: 1 tasks exist"):
        command.downgrade(cfg, "0008")

    assert _schema(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0009"
    engine.dispose()


@pytest.mark.parametrize(
    "insert",
    [
        "INSERT INTO usage (id, org_id, message_id, period, created_at) VALUES"
        " ('u1', 'acme', 'm1', '2026-12', '2026-12-26 00:00:00')",
        "INSERT INTO subscriptions (org_id, status, created_at) VALUES ('acme', 'none', '2026-12-26')",
    ],
    ids=["usage", "subscription"],
)
def test_0014_downgrade_refuses_while_billing_rows_exist_and_changes_nothing(tmp_path, insert):
    url = f"sqlite:///{tmp_path / 'bill.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0014")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(insert))
    before = _schema(engine)

    with pytest.raises(RuntimeError, match="cannot downgrade 0014"):
        command.downgrade(cfg, "0013")

    assert _schema(engine) == before
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM usage"))
        conn.execute(text("DELETE FROM subscriptions"))
    command.downgrade(cfg, "0013")
    assert "usage" not in inspect(engine).get_table_names()
    engine.dispose()


QUEUED = (
    "UPDATE drafts SET send_not_before = '2026-12-08', send_request_id = '{}', send_requested_by = 'r',"
    " send_requested_at = '2026-12-07', send_request_hash = 'h', send_request_version = 1,"
    " send_expires_at = '2026-12-09'"
).format("0" * 32)


def _at_0016(tmp_path, before: str = ""):
    url = f"sqlite:///{tmp_path / 'q.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "0003")
    engine = create_engine(url)
    _seed_0003(engine)
    command.upgrade(cfg, "0015")
    if before:
        with engine.begin() as conn:
            conn.execute(text(before))
    command.upgrade(cfg, "0016")
    return cfg, engine


def test_0016_makes_no_request_out_of_an_old_deferral(tmp_path):
    _, engine = _at_0016(tmp_path, "UPDATE drafts SET status = 'approved', send_not_before = '2026-12-08'")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM drafts")).mappings().one()
    assert row["send_not_before"] is not None
    assert [row[c] for c in models.SEND_REQUEST_COLUMNS] == [None] * 6
    engine.dispose()


def test_0016_refuses_half_a_request_and_lets_old_code_claim(tmp_path):
    _, engine = _at_0016(tmp_path)
    for column in models.SEND_REQUEST_COLUMNS:
        with engine.begin() as conn:
            conn.execute(text(QUEUED))
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(f"UPDATE drafts SET {column} = NULL"))
    with engine.begin() as conn:  # what the claim before 0016 writes: it does not know the columns
        old = "UPDATE drafts SET status = 'sending', version = version + 1, send_not_before = NULL"
        assert conn.execute(text(old)).rowcount == 1
    engine.dispose()


def test_0016_downgrade_refuses_while_a_send_is_queued(tmp_path):
    cfg, engine = _at_0016(tmp_path)
    with engine.begin() as conn:
        conn.execute(text(QUEUED))
    before = _schema(engine)
    with pytest.raises(RuntimeError, match="1 sends are queued"):
        command.downgrade(cfg, "0015")
    assert _schema(engine) == before
    with engine.begin() as conn:
        nulls = ", ".join(f"{c} = NULL" for c in models.SEND_REQUEST_COLUMNS)
        conn.execute(text(f"UPDATE drafts SET {nulls}"))
    command.downgrade(cfg, "0015")
    assert "send_request_id" not in _schema(engine)["drafts"]
    engine.dispose()


def _at_0017(tmp_path):
    """A contact written before 0017, then the upgrade."""
    cfg = _config(f"sqlite:///{tmp_path / 'c.db'}")
    command.upgrade(cfg, "0016")
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    with engine.begin() as conn:
        conn.execute(text(OLD_CONTACT), {"i": uuid.uuid4().hex, "e": "ana@example.com"})
    command.upgrade(cfg, "0017")
    return cfg, engine


# What the code before 0017 writes.
OLD_CONTACT = (
    "INSERT INTO contacts (id, org_id, email, timezone, consents, opted_out, updated_at)"
    " VALUES (:i, 'acme', :e, 'UTC', '[\"email\"]', true, '2026-12-01 00:00:00')"
)


def test_0017_keeps_contacts_and_old_code_can_still_write(tmp_path):
    _, engine = _at_0017(tmp_path)
    with engine.begin() as conn:
        conn.execute(text(OLD_CONTACT), {"i": uuid.uuid4().hex, "e": "ben@example.com"})
        rows = conn.execute(text("SELECT * FROM contacts")).mappings().all()
    assert [(r["opted_out"], r["name"], r["phone"], r["last_interaction_on"]) for r in rows] == [
        (1, None, None, None)
    ] * 2
    for phone in ("886912345678", "+1234567", "+1234567890123456"):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("UPDATE contacts SET phone = :p"), {"p": phone})
    engine.dispose()


@pytest.mark.parametrize(
    "value", ["name = 'Ana'", "phone = '+886912345678'", "last_interaction_on = '2026-12-01'"]
)
def test_0017_downgrade_refuses_while_details_exist(tmp_path, value):
    cfg, engine = _at_0017(tmp_path)
    before = _schema(engine)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE contacts SET {value}"))
    with pytest.raises(RuntimeError, match="0017: 1 contacts have"):
        command.downgrade(cfg, "0016")
    assert _schema(engine) == before
    with engine.begin() as conn:
        conn.execute(text("UPDATE contacts SET name = NULL, phone = NULL, last_interaction_on = NULL"))
    command.downgrade(cfg, "0016")
    assert "phone" not in _schema(engine)["contacts"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM contacts")).scalar_one() == 1
    engine.dispose()


def _at_0018(tmp_path):
    """A contact written before 0018, then the upgrade."""
    cfg, engine = _at_0017(tmp_path)
    command.upgrade(cfg, "0018")
    return cfg, engine


def test_0018_keeps_contacts_backfills_nothing_and_old_code_can_still_write(tmp_path):
    _, engine = _at_0018(tmp_path)
    with engine.begin() as conn:
        conn.execute(text(OLD_CONTACT), {"i": uuid.uuid4().hex, "e": "ben@example.com"})
        rows = conn.execute(text("SELECT * FROM contacts")).mappings().all()
        assert conn.execute(text("SELECT count(*) FROM org_automation")).scalar_one() == 0
    assert [(r["paused"], r["paused_by"], r["paused_at"], r["revoked"]) for r in rows] == [
        (0, None, None, "[]")
    ] * 2
    for half in ("paused = true", "paused_by = 'r'", "paused_at = '2027-01-01'"):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(f"UPDATE contacts SET {half}"))
    engine.dispose()


PAUSED_ORG = "INSERT INTO org_automation VALUES ('acme', true, 'r', '2027-01-01', 1)"


@pytest.mark.parametrize(
    ("change", "undo", "said"),
    [
        (PAUSED_ORG, "UPDATE org_automation SET paused = false", "1 orgs are paused, and 0 contacts"),
        (
            "UPDATE contacts SET paused = true, paused_by = 'r', paused_at = '2027-01-01'",
            "UPDATE contacts SET paused = false, paused_by = NULL, paused_at = NULL",
            "0 orgs are paused, and 1 contacts",
        ),
        (
            "UPDATE contacts SET revoked = '[\"sms\"]'",
            "UPDATE contacts SET revoked = '[]'",
            "0 orgs are paused, and 1 contacts",
        ),
    ],
    ids=["org", "contact", "revoked"],
)
def test_0018_downgrade_refuses_while_something_is_stopped(tmp_path, change, undo, said):
    cfg, engine = _at_0018(tmp_path)
    before = _schema(engine)
    with engine.begin() as conn:
        conn.execute(text(change))
    with pytest.raises(RuntimeError, match=f"0018: {said}"):
        command.downgrade(cfg, "0017")
    assert _schema(engine) == before
    with engine.begin() as conn:
        conn.execute(text(undo))
    command.downgrade(cfg, "0017")
    assert "org_automation" not in _schema(engine) and "revoked" not in _schema(engine)["contacts"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM contacts")).scalar_one() == 1
    engine.dispose()


def test_0020_up_and_down_keep_the_extractions(tmp_path):
    cfg, engine = _config(f"sqlite:///{tmp_path / 'w.db'}"), None
    command.upgrade(cfg, "0019")
    engine = create_engine(f"sqlite:///{tmp_path / 'w.db'}")
    before, org = _schema(engine), "acme"
    document, extraction = uuid.uuid4().hex, uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO documents VALUES (:d, :o, 's', 'application/pdf', 1, x'00', '2027-01-01')"),
            {"d": document, "o": org},
        )
        conn.execute(
            text(
                "INSERT INTO extractions (id, org_id, document_id, status, doc_type, fields, original_fields,"
                " issues, ocr_engine, version, created_at)"
                " VALUES (:x, :o, :d, 'validated', 'invoice', '[]', '[]', '[]', 'f', 1, '2027-01-01')"
            ),
            {"x": extraction, "o": org, "d": document},
        )
    command.upgrade(cfg, "0020")
    insert = (
        "INSERT INTO extraction_deliveries (id, org_id, extraction_id, extraction_version, extraction_status,"
        " state, attempts, next_attempt_at, claimed_at, version, created_at)"
        " VALUES (:i, :o, :x, :v, :status, :state, 0, '2027-01-01', :claimed, 1, '2027-01-01')"
    )
    good = {"o": org, "x": extraction, "v": 1, "status": "validated", "state": "pending", "claimed": None}
    with engine.begin() as conn:  # what was validated before is not queued
        assert conn.execute(text("SELECT count(*) FROM extraction_deliveries")).scalar_one() == 0
        conn.execute(text(insert), {**good, "i": uuid.uuid4().hex})
    for bad in (
        {},  # a second one for the same version
        {"v": 2, "status": "needs_review"},
        {"v": 2, "status": "rejected"},
        {"v": 2, "state": "sending"},  # a claim without its time
        {"v": 2, "claimed": "2027-01-01"},
        {"v": 2, "state": "lost"},
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(insert), {**good, **bad, "i": uuid.uuid4().hex})
    command.downgrade(cfg, "0019")
    assert _schema(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM extractions")).scalar_one() == 1
    engine.dispose()


def test_0021_up_and_down_keep_the_members(tmp_path):
    cfg = _config(f"sqlite:///{tmp_path / 'n.db'}")
    command.upgrade(cfg, "0020")
    engine = create_engine(f"sqlite:///{tmp_path / 'n.db'}")
    before, user = _schema(engine), uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO orgs VALUES ('acme', 'Acme', '2027-01-01')"))
        conn.execute(text("INSERT INTO members VALUES (:u, 'acme', 'owner', '2027-01-01')"), {"u": user})
    command.upgrade(cfg, "0021")
    setting = "INSERT INTO notice_settings VALUES (:u, 'acme', :email, :invoice, :digest, '2027-01-01')"
    notice = (
        "INSERT INTO notices (id, org_id, user_id, type, dedupe_key, state, attempts, next_attempt_at,"
        " expires_at, claimed_at, version, created_at) VALUES (:i, 'acme', :u, :type, 'k', :state, 0,"
        " '2027-01-01', '2027-01-02', :claimed, 1, '2027-01-01')"
    )
    good = {"u": user, "type": "digest", "state": "pending", "claimed": None}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM notice_settings")).scalar_one() == 0  # all off
        conn.execute(text(notice), {**good, "i": uuid.uuid4().hex})
    bad = [
        (notice, good),  # the same key twice
        *((notice, {**good, "u": uuid.uuid4().hex, **c}) for c in ({"state": "sending"}, {"type": "reply"})),
        *((notice, {**good, "u": uuid.uuid4().hex, **c}) for c in ({"state": "lost"}, {"claimed": "2027"})),
        (setting, {"u": user, "email": None, "invoice": True, "digest": False}),
        (setting, {"u": user, "email": "a@example.com", "invoice": False, "digest": False}),
    ]
    for statement, values in bad:
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(statement), {**values, "i": uuid.uuid4().hex})
    with engine.begin() as conn:
        conn.execute(text(setting), {"u": user, "email": "a@example.com", "invoice": True, "digest": False})
    command.downgrade(cfg, "0020")
    assert _schema(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM members")).scalar_one() == 1
    engine.dispose()


def test_0022_up_and_down_keep_the_drafts(tmp_path):
    cfg = _config(f"sqlite:///{tmp_path / 'c.db'}")
    command.upgrade(cfg, "0021")
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    before, org = _schema(engine), "acme"
    message, draft = uuid.uuid4().hex, uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO messages (id, org_id, provider, provider_id, thread_id, sender, subject, body,"
                " received_at, source, created_at)"
                " VALUES (:m, :o, 'fake', 'p', 't', 's', 's', 'b', '2027-01-01', 'email', '2027-01-01')"
            ),
            {"m": message, "o": org},
        )
        conn.execute(
            text(
                "INSERT INTO drafts (id, org_id, message_id, status, body, original_body, category,"
                " category_confidence, urgency, citations, retrieved_passage_ids, guardrail_flags,"
                " guardrail_reasons, auto_send_allowed, model, flag_acks, created_at)"
                " VALUES (:d, :o, :m, 'approved', 'b', 'b', 'other', 1, 'low', '[]', '[]', '[]', '[]', 1,"
                " 'm', '[]', '2027-01-01')"
            ),
            {"d": draft, "o": org, "m": message},
        )
    command.upgrade(cfg, "0022")
    insert = (
        "INSERT INTO crm_syncs (id, org_id, draft_id, state, steps, attempts, next_attempt_at, claimed_at,"
        " version, created_at) VALUES (:i, :o, :d, :state, '{}', 0, '2027-01-01', :claimed, 1, '2027-01-01')"
    )
    good = {"o": org, "d": draft, "state": "pending", "claimed": None}
    for bad in (
        {"state": "syncing"},  # a claim without its time
        {"claimed": "2027-01-01"},
        {"state": "lost"},
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(insert), {**good, **bad, "i": uuid.uuid4().hex})
    with engine.begin() as conn:  # what was approved before is not queued
        assert conn.execute(text("SELECT count(*) FROM crm_syncs")).scalar_one() == 0
        conn.execute(text(insert), {**good, "i": uuid.uuid4().hex})
    with pytest.raises(IntegrityError), engine.begin() as conn:  # a second one for the draft
        conn.execute(text(insert), {**good, "i": uuid.uuid4().hex})
    command.downgrade(cfg, "0021")
    assert _schema(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM drafts")).scalar_one() == 1
    engine.dispose()


def test_0023_up_and_down_keep_the_extractions(tmp_path):
    cfg = _config(f"sqlite:///{tmp_path / 'i.db'}")
    command.upgrade(cfg, "0022")
    engine = create_engine(f"sqlite:///{tmp_path / 'i.db'}")
    before, document = _schema(engine), uuid.uuid4().hex
    extractions = [uuid.uuid4().hex for _ in range(2)]
    with engine.begin() as conn:
        for n, x in enumerate(extractions):
            conn.execute(
                text("INSERT INTO documents VALUES (:d, 'acme', :s, 'application/pdf', 1, x'00', '2027')"),
                {"d": f"{n}{document[1:]}", "s": str(n)},
            )
            conn.execute(
                text(
                    "INSERT INTO extractions (id, org_id, document_id, status, doc_type, fields,"
                    " original_fields, issues, ocr_engine, version, created_at)"
                    " VALUES (:x, 'acme', :d, 'approved', 'invoice', '[]', '[]', '[]', 'f', 1, '2027-01-01')"
                ),
                {"x": x, "d": f"{n}{document[1:]}"},
            )
    command.upgrade(cfg, "0023")
    insert = (
        "INSERT INTO invoices (id, org_id, extraction_id, extraction_version, extraction_status,"
        " confirmed_by, customer_name, total, currency, state, attempts, next_attempt_at, claimed_at,"
        " request_round, invoice_external_id, version, created_at)"
        " VALUES (:i, 'acme', :x, 1, :status, 'r', 'c', :total, 'USD', :state, 0,"
        " '2027-01-01', :claimed, 0, :external, 1, '2027-01-01')"
    )
    good = {"x": extractions[0], "status": "approved", "total": "10.10", "state": "pending"}
    good |= {"claimed": None, "external": None}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM invoices")).scalar_one() == 0  # none by itself
        conn.execute(text(insert), {**good, "i": uuid.uuid4().hex})
    other = {"x": extractions[1]}
    for bad in (
        {},  # a second one for the same extraction
        {**other, "status": "needs_review"},
        {**other, "status": "rejected"},
        {**other, "state": "sending"},  # a claim without its time
        {**other, "state": "synced"},  # without the invoice's id
        {**other, "external": "7"},
        {**other, "state": "lost"},
        {**other, "total": "0"},
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(insert), {**good, **bad, "i": uuid.uuid4().hex})
    command.downgrade(cfg, "0022")
    assert _schema(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM extractions")).scalar_one() == 2
    engine.dispose()
