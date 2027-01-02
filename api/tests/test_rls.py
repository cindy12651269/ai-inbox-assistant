"""Row level security (migration 0012, ADR 0025), on a real Postgres with the schema from Alembic
and connected as inbox_app."""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("alembic")

from alembic import command  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import ProgrammingError  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.models import (  # noqa: E402
    ContactMemory,
    CrmSync,
    DraftRecord,
    Extraction,
    ExtractionDelivery,
    Invoice,
    Member,
    Message,
    Notice,
    NoticeSetting,
    Org,
    OrgAutomation,
    SendWorker,
    StripeEvent,
    Subscription,
    Task,
    Usage,
)
from app.db.org import bind_org  # noqa: E402
from app.db.role_check import UnsafeRole, require_safe_role  # noqa: E402
from app.db.session import make_sessionmaker  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.demo_factories import fill_org  # noqa: E402
from tests.factories import NOW  # noqa: E402
from tests.pg import URL, drop_everything, empty_database, needs_postgres  # noqa: E402
from tests.test_migrations import _config  # noqa: E402

API_DIR = Path(__file__).resolve().parent.parent
UNPROTECTED = {"alembic_version", "demo_sessions", "demo_usage"}
ORG_TABLES = sorted(
    name
    for name, table in Base.metadata.tables.items()
    # orgs and members are read-only for the app and have their own tests (test_auth.py).
    if "org_id" in table.columns and name not in UNPROTECTED | {"orgs", "members"}
)
A, B = "acme", "globex"
# What inbox_app may not do at all, so the grant refuses before any policy is asked.
NEVER_UPDATED = {"audit_log", "usage", "stripe_events"}
NEVER_DELETED = {
    "usage",
    "stripe_events",
    "subscriptions",
    "org_automation",
    "send_workers",
    "extraction_deliveries",
    "crm_syncs",
    "notice_settings",
    "notices",
    "invoices",
}


def _url(username: str, password: str) -> str:
    return make_url(URL).set(username=username, password=password).render_as_string(hide_password=False)


def _seed(owner) -> None:
    """A row in every org table for both orgs, written by the owner of the test server."""
    with make_sessionmaker(owner)() as session:
        for org in (A, B):
            fill_org(session, org)
            session.add_all(
                [
                    ContactMemory(org_id=org, contact_key="k", text="t", source="manual", created_by="r"),
                    Task(org_id=org, kind="todo", title="t", created_by="r"),
                    Org(org_id=org, name=org),
                    SendWorker(org_id=org, seen_at=NOW),
                    OrgAutomation(org_id=org, paused=True, changed_by="r", changed_at=NOW, version=1),
                ]
            )
            session.flush()
            message = session.scalars(select(Message.id).where(Message.org_id == org)).first()
            user = uuid.uuid4()
            session.add(Member(user_id=user, org_id=org, role="owner"))
            session.flush()
            extraction = session.scalars(select(Extraction.id).where(Extraction.org_id == org)).first()
            draft = session.scalars(select(DraftRecord.id).where(DraftRecord.org_id == org)).first()
            session.add_all(
                [
                    CrmSync(org_id=org, draft_id=draft, state="pending", next_attempt_at=NOW),
                    NoticeSetting(
                        user_id=user,
                        org_id=org,
                        email=f"owner@{org}.example.com",
                        invoice=True,
                        digest=False,
                        updated_at=NOW,
                    ),
                    Notice(
                        org_id=org,
                        user_id=user,
                        type="digest",
                        dedupe_key="digest:2026-12-09",
                        state="pending",
                        next_attempt_at=NOW,
                        expires_at=NOW,
                    ),
                    ExtractionDelivery(
                        org_id=org,
                        extraction_id=extraction,
                        extraction_version=1,
                        extraction_status="validated",
                        state="pending",
                        next_attempt_at=NOW,
                    ),
                    Invoice(
                        org_id=org,
                        extraction_id=extraction,
                        extraction_version=1,
                        extraction_status="validated",
                        confirmed_by="r",
                        customer_name="Made-up customer",
                        total=Decimal("10.10"),
                        currency="USD",
                        state="pending",
                        next_attempt_at=NOW,
                    ),
                    Usage(org_id=org, message_id=message, period="2026-12"),
                    Subscription(org_id=org, stripe_customer_id=f"cus_{org}"),
                    StripeEvent(event_id=f"evt_{org}", org_id=org, type="t"),
                ]
            )
        session.execute(text("UPDATE audit_log SET org_id = substr(entity, 5) WHERE entity LIKE 'org:%'"))
        session.execute(text("UPDATE audit_log SET org_id = payload->>'org_id' WHERE entity = 'other:1'"))
        session.commit()


@pytest.fixture
def database():
    """(owner engine, URL of the same database as inbox_app)."""
    owner = empty_database()
    command.upgrade(_config(URL.replace("%", "%%")), "head")
    password = secrets.token_urlsafe(24)
    with owner.begin() as conn:
        conn.execute(text(f"ALTER ROLE inbox_app LOGIN PASSWORD '{password}'"))
    _seed(owner)
    yield owner, _url("inbox_app", password)
    drop_everything(owner)
    owner.dispose()


@pytest.fixture
def app(database):
    """A connection as inbox_app, rolled back after the test."""
    engine = create_engine(database[1])
    with engine.connect() as conn:
        yield conn
        conn.rollback()
    engine.dispose()


def _bind(conn, org: str) -> None:
    conn.execute(text("SELECT set_config('app.org_id', :org, true)"), {"org": org})


def _rowcount(conn, statement: str, **params) -> int:
    with conn.begin_nested() as savepoint:
        count = conn.execute(text(statement), params).rowcount
        savepoint.rollback()
    return count


def _refused(conn, statement: str, match: str, **params) -> None:
    savepoint = conn.begin_nested()
    with pytest.raises(ProgrammingError, match=match):
        conn.execute(text(statement), params)
    savepoint.rollback()


def _row_of(owner, table: str, org: str) -> str:
    """An existing row of `org` as JSON, with a new id."""
    with owner.connect() as conn:
        query = text(f"SELECT to_jsonb(t) FROM {table} t WHERE org_id = :org LIMIT 1")
        row = conn.execute(query, {"org": org}).scalar_one()
    return json.dumps({**row, "id": str(uuid.uuid4())})


INSERT = "INSERT INTO {t} SELECT * FROM jsonb_populate_record(NULL::{t}, CAST(:row AS jsonb))"


@needs_postgres
def test_the_org_tables_are_the_ones_expected():
    assert len(ORG_TABLES) == 22 and "audit_log" in ORG_TABLES


@needs_postgres
@pytest.mark.parametrize("table", ORG_TABLES)
def test_an_org_reads_and_changes_only_its_own_rows(database, app, table):
    owner, _ = database
    _bind(app, A)
    assert set(app.scalars(text(f"SELECT org_id FROM {table}"))) == {A}  # no filter in the query
    if table in NEVER_UPDATED:
        _refused(app, f"UPDATE {table} SET org_id = org_id", "permission denied")
    else:
        assert _rowcount(app, f"UPDATE {table} SET org_id = org_id WHERE org_id = :b", b=B) == 0
        _refused(app, f"UPDATE {table} SET org_id = :b", "row-level security", b=B)
    if table in NEVER_DELETED:
        _refused(app, f"DELETE FROM {table}", "permission denied")
    else:
        assert _rowcount(app, f"DELETE FROM {table} WHERE org_id = :b", b=B) == 0
    _refused(app, INSERT.format(t=table), "row-level security", row=_row_of(owner, table, B))


@needs_postgres
@pytest.mark.parametrize("table", ORG_TABLES)
@pytest.mark.parametrize("bound", [None, ""])
def test_with_no_org_there_are_no_rows(database, app, table, bound):
    owner, _ = database
    if bound is not None:
        _bind(app, bound)
    assert app.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
    if table not in NEVER_UPDATED:
        assert _rowcount(app, f"UPDATE {table} SET org_id = org_id") == 0
    if table not in NEVER_DELETED:
        assert _rowcount(app, f"DELETE FROM {table}") == 0
    _refused(app, INSERT.format(t=table), "row-level security", row=_row_of(owner, table, A))


@needs_postgres
def test_a_query_that_forgets_its_filter_still_sees_one_org(database):
    engine = create_engine(database[1])
    with make_sessionmaker(engine)() as session:
        bind_org(session, A)
        assert {m.org_id for m in session.scalars(select(Message))} == {A}
    engine.dispose()


AUDIT = (
    "INSERT INTO audit_log (id, created_at, actor, action, entity, payload, org_id)"
    " VALUES (gen_random_uuid(), now(), 'a', 'x', 'y', '{}', :org)"
)


@needs_postgres
@pytest.mark.parametrize("bound", [None, A])
def test_system_audit_rows_can_be_written_with_and_without_an_org(app, bound):
    if bound:
        _bind(app, bound)
    assert app.execute(text(AUDIT), {"org": None}).rowcount == 1
    _refused(app, AUDIT, "row-level security", org=B)
    if not bound:
        _refused(app, AUDIT, "row-level security", org=A)
    # Written, and then invisible to the app: they belong to no org.
    assert app.execute(text("SELECT count(*) FROM audit_log WHERE org_id IS NULL")).scalar_one() == 0


@needs_postgres
def test_audit_rows_are_deleted_only_for_the_bound_expired_visitor(database, app):
    owner, _ = database
    live, over = str(uuid.uuid4()), str(uuid.uuid4())
    with owner.begin() as conn:
        for org, expiry in ((live, "1 hour"), (over, "-1 hour")):
            conn.execute(
                text(
                    "INSERT INTO demo_sessions (org_id, created_at, expires_at)"
                    " VALUES (:org, now(), now() + CAST(:expiry AS interval))"
                ),
                {"org": org, "expiry": expiry},
            )
            conn.execute(text(AUDIT), {"org": org})
    delete = "DELETE FROM audit_log"
    for org, deleted in ((A, 0), (live, 0), (over, 1)):
        _bind(app, org)  # A is no demo visitor: its rows stay
        assert _rowcount(app, delete) == deleted, org
    _bind(app, live)
    assert _rowcount(app, delete + " WHERE org_id = :org", org=over) == 0


@needs_postgres
def test_every_public_table_has_forced_rls_and_a_policy(database):
    query = text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,"
        " (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies,"
        " EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'org_id'"
        " AND NOT a.attisdropped) AS has_org"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
    )
    with database[0].connect() as conn:
        tables = {r.relname: r for r in conn.execute(query)}
    unprotected = {
        name
        for name, t in tables.items()
        if not (t.has_org and t.relrowsecurity and t.relforcerowsecurity and t.policies)
    }
    assert unprotected == UNPROTECTED


@needs_postgres
def test_upgrade_backfills_and_downgrade_changes_no_data(caplog):
    owner = empty_database()
    cfg = _config(URL.replace("%", "%%"))
    try:
        command.upgrade(cfg, "0011")
        with owner.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_log (id, created_at, actor, action, entity, payload) VALUES"
                    " (gen_random_uuid(), now(), 'a', 'x', 'y', '{\"org_id\": \"acme\"}'),"
                    " (gen_random_uuid(), now(), 'a', 'demo.reserve', 'demo:usage', '{}')"
                )
            )
        with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"):
            command.upgrade(cfg, "head")
        assert "system actions: demo.reserve=1" in caplog.text and "UNRESOLVED: none" in caplog.text
        rows = text("SELECT action, org_id FROM audit_log ORDER BY action")
        with owner.connect() as conn:
            before = [tuple(r) for r in conn.execute(rows)]
        assert before == [("demo.reserve", None), ("x", "acme")]

        command.downgrade(cfg, "0011")
        state = text(
            "SELECT (SELECT count(*) FROM pg_policy),"
            " (SELECT count(*) FROM pg_class WHERE relrowsecurity OR relforcerowsecurity)"
        )
        with owner.connect() as conn:
            assert tuple(conn.execute(state).one()) == (0, 0)
            assert [tuple(r) for r in conn.execute(rows)] == before
        command.upgrade(cfg, "head")
    finally:
        drop_everything(owner)
        owner.dispose()


# --- the role check ------------------------------------------------------------------------------


@pytest.fixture
def roles():
    """A database left at 0011, and a maker of throwaway login roles on it."""
    owner = empty_database()
    command.upgrade(_config(URL.replace("%", "%%")), "0011")
    made: list[str] = []

    def make(attributes: str = "", member_of: str | None = None, owns_a_table: bool = False) -> str:
        name, password = f"t_{uuid.uuid4().hex[:12]}", secrets.token_urlsafe(24)
        with owner.begin() as conn:
            conn.execute(text(f"CREATE ROLE {name} LOGIN PASSWORD '{password}' {attributes}"))
            made.append(name)
            if member_of is not None:
                group = f"{name}_g"
                conn.execute(text(f"CREATE ROLE {group} NOLOGIN {member_of}"))
                conn.execute(text(f"GRANT {group} TO {name}"))
                made.append(group)
            if owns_a_table:
                conn.execute(text(f"CREATE TABLE {name}_t (id int)"))
                conn.execute(text(f"ALTER TABLE {name}_t OWNER TO {name}"))
        return _url(name, password)

    yield owner, make
    with owner.begin() as conn:
        for name in reversed(made):
            conn.execute(text(f"DROP TABLE IF EXISTS {name}_t"))
            conn.execute(text(f"DROP ROLE {name}"))
    drop_everything(owner)
    owner.dispose()


WRONG = {
    "superuser": ({"attributes": "SUPERUSER"}, "superuser"),
    "bypassrls": ({"attributes": "BYPASSRLS"}, "BYPASSRLS"),
    "member of a bypassrls role": ({"member_of": "BYPASSRLS"}, "BYPASSRLS"),
    "table owner": ({"owns_a_table": True}, "owns"),
}


@needs_postgres
@pytest.mark.parametrize("kind", WRONG)
def test_a_wrong_role_stops_start_sh_before_any_migration(roles, kind):
    owner, make = roles
    options, reason = WRONG[kind]
    url = make(**options)
    env = {
        **os.environ,
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "APP_ENV": "production",
        "DEMO_MODE": "true",
        "DEMO_SECRET": "s" * 32,
        "DATABASE_URL": url,
        "MIGRATION_DATABASE_URL": URL,
    }
    done = subprocess.run(
        ["sh", "start.sh"], cwd=API_DIR, env=env, capture_output=True, text=True, timeout=60
    )

    output = done.stdout + done.stderr
    assert done.returncode != 0 and "database role check failed" in output and reason in output
    assert make_url(url).password not in output and "://" not in output
    with owner.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0011"
    with pytest.raises(UnsafeRole, match=reason):
        require_safe_role(url)


@needs_postgres
def test_inbox_app_passes_and_the_app_checks_again_at_startup(database):
    require_safe_role(database[1])
    settings = {
        "APP_ENV": "production",
        "DATABASE_URL": database[1],
        "SUPABASE_URL": "https://project.supabase.test",
    }
    with TestClient(create_app(Settings.from_env(settings))) as client:
        assert client.get("/health").status_code == 200
    with (
        pytest.raises(UnsafeRole),
        TestClient(create_app(Settings.from_env({**settings, "DATABASE_URL": URL}))),
    ):
        pass


@pytest.mark.parametrize(
    "url", [None, "sqlite://", "postgresql://u:s3ntinel-pw@127.0.0.1:1/none", "s3ntinel-pw"]
)
def test_the_check_fails_closed_without_repeating_the_url(url):
    with pytest.raises(UnsafeRole) as refused:
        require_safe_role(url)
    assert "s3ntinel" not in str(refused.value)


def test_the_check_is_for_production_only(monkeypatch):
    from app.cli import check_db_role

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    check_db_role.main()
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(SystemExit, match="database role check failed"):
        check_db_role.main()
