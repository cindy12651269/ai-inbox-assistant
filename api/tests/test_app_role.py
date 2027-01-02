"""The app's database role (migration 0011, ADR 0025), and how the start script hands out the two
database URLs."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("alembic")

from alembic import command  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import ProgrammingError  # noqa: E402

from app.db.base import Base  # noqa: E402
from tests.pg import URL, drop_everything, empty_database, needs_postgres  # noqa: E402
from tests.test_migrations import _config  # noqa: E402
from tests.test_org_call_sites import run_command_line_tools, run_demo  # noqa: E402

API_DIR = Path(__file__).resolve().parent.parent
ALL = {"SELECT", "INSERT", "UPDATE", "DELETE"}
# A new table must be listed here, so that its grants are a decision and not an accident.
EXPECTED = {
    **dict.fromkeys(
        (
            "messages",
            "drafts",
            "contacts",
            "contact_memories",
            "tasks",
            "documents",
            "message_attachments",
            "extractions",
            "kb_documents",
            "kb_chunks",
            "demo_sessions",
            "demo_usage",
        ),
        ALL,
    ),
    "audit_log": ALL - {"UPDATE"},
    "orgs": {"SELECT"},
    "members": {"SELECT"},
    "usage": {"SELECT", "INSERT"},
    "stripe_events": {"SELECT", "INSERT"},
    "subscriptions": {"SELECT", "INSERT", "UPDATE"},
    "triage_steps": ALL,
    "org_automation": {"SELECT", "INSERT", "UPDATE"},
    "send_workers": {"SELECT", "INSERT", "UPDATE"},
    "extraction_deliveries": {"SELECT", "INSERT", "UPDATE"},
    "crm_syncs": {"SELECT", "INSERT", "UPDATE"},
    "invoices": {"SELECT", "INSERT", "UPDATE"},
    "notice_settings": {"SELECT", "INSERT", "UPDATE"},
    "notices": {"SELECT", "INSERT", "UPDATE"},
    "alembic_version": set(),
}


def _privileges(engine, table: str) -> set[str]:
    query = text("SELECT has_table_privilege('inbox_app', :table, :privilege)")
    with engine.connect() as conn:
        return {
            p
            for p in sorted(ALL | {"TRUNCATE", "REFERENCES", "TRIGGER"})
            if conn.execute(query, {"table": table, "privilege": p}).scalar_one()
        }


@pytest.fixture
def migrated():
    """(owner engine, alembic config, URL of the same database as inbox_app)."""
    owner = empty_database()
    cfg = _config(URL.replace("%", "%%"))
    command.upgrade(cfg, "head")
    password = secrets.token_urlsafe(24)  # a throwaway role on a throwaway server
    with owner.begin() as conn:
        conn.execute(text(f"ALTER ROLE inbox_app LOGIN PASSWORD '{password}'"))
    app_url = make_url(URL).set(username="inbox_app", password=password)
    yield owner, cfg, app_url.render_as_string(hide_password=False)
    drop_everything(owner)
    owner.dispose()


@needs_postgres
def test_grants_on_every_table(migrated):
    owner, _, _ = migrated
    tables = set(inspect(owner).get_table_names())
    assert set(Base.metadata.tables) <= tables == set(EXPECTED)
    assert {t: _privileges(owner, t) for t in tables} == EXPECTED


@needs_postgres
def test_a_later_table_starts_read_only(migrated):
    owner, _, _ = migrated
    with owner.begin() as conn:
        conn.execute(text("CREATE TABLE later (id int)"))
    try:
        assert _privileges(owner, "later") == {"SELECT"}
    finally:
        with owner.begin() as conn:
            conn.execute(text("DROP TABLE later"))


@needs_postgres
def test_the_role_is_ordinary_and_cannot_change_the_audit_log_or_the_schema(migrated):
    owner, _, app_url = migrated
    with owner.connect() as conn:
        role = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles"
                " WHERE rolname = 'inbox_app'"
            )
        ).one()
        owned = conn.execute(text("SELECT count(*) FROM pg_tables WHERE tableowner = 'inbox_app'"))
        assert tuple(role) == (False, False, False, False) and owned.scalar_one() == 0
    app = create_engine(app_url)
    try:
        for statement in (
            "UPDATE audit_log SET actor = 'x'",
            "CREATE TABLE mine (id int)",
            "ALTER TABLE messages DISABLE TRIGGER ALL",
            "DROP TABLE messages",
        ):
            with pytest.raises(ProgrammingError, match="permission denied|must be owner"):
                with app.begin() as conn:
                    conn.execute(text(statement))
    finally:
        app.dispose()


@needs_postgres
def test_downgrade_revokes_and_keeps_the_role_and_upgrade_can_be_repeated(migrated):
    owner, cfg, app_url = migrated
    command.downgrade(cfg, "0010")
    assert all(not _privileges(owner, t) for t in inspect(owner).get_table_names())
    with owner.connect() as conn:
        assert conn.execute(text("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'inbox_app'")).scalar_one()
    command.upgrade(cfg, "head")  # the role is there already: its login and password stay
    assert _privileges(owner, "messages") == ALL
    app = create_engine(app_url)
    with app.connect() as conn:
        assert conn.execute(text("SELECT current_user")).scalar_one() == "inbox_app"
    app.dispose()


@needs_postgres
def test_the_demo_runs_as_inbox_app(migrated, monkeypatch):
    owner, _, app_url = migrated
    app = create_engine(app_url)
    org_id = run_demo(app, app_url, monkeypatch)
    app.dispose()
    with owner.connect() as conn:  # the owner of the test server sees past the policies
        for table in (t for t in Base.metadata.tables if t not in ("demo_sessions", "demo_usage")):
            query = text(f"SELECT count(*) FROM {table} WHERE org_id = :org")
            assert conn.execute(query, {"org": org_id}).scalar_one() == 0, table
        system = text("SELECT action, org_id FROM audit_log WHERE action IN ('demo.reserve', 'demo.settle')")
        assert sorted(tuple(r) for r in conn.execute(system)) == [
            ("demo.reserve", None),
            ("demo.settle", None),
        ]


@needs_postgres
def test_the_command_line_tools_run_as_inbox_app(migrated, monkeypatch, tmp_path):
    owner, _, app_url = migrated
    run_command_line_tools(owner, app_url, monkeypatch, tmp_path)


@pytest.mark.parametrize("demo", ["true", "false"])
def test_start_script_gives_the_owner_url_to_alembic_only(tmp_path, demo):
    seen = tmp_path / "seen"
    for name in ("alembic", "python", "uvicorn"):
        stub = tmp_path / name
        stub.write_text(f'#!/bin/sh\necho "{name} ${{MIGRATION_DATABASE_URL:-unset}}" >> "{seen}"\n')
        stub.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "DEMO_MODE": demo,
        "MIGRATION_DATABASE_URL": "owner-url",
        "DATABASE_URL": "app-url",
    }
    done = subprocess.run(
        ["sh", str(API_DIR / "start.sh")], env=env, capture_output=True, text=True, check=True
    )
    ran = seen.read_text().splitlines()
    expected = ["python unset", "alembic owner-url", "python unset", "uvicorn unset"]
    assert ran == (expected if demo == "true" else ["python unset", "uvicorn unset"])
    assert "-url" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    "variables",
    [
        {"MIGRATION_DATABASE_URL": "sqlite:///{owner}", "DATABASE_URL": "sqlite:///{app}"},
        {"MIGRATION_DATABASE_URL": "  ", "DATABASE_URL": "sqlite:///{owner}"},
        {"DATABASE_URL": "sqlite:///{owner}"},
    ],
)
def test_migrations_use_the_owner_url_and_fall_back_to_the_app_url(tmp_path, monkeypatch, variables):
    paths = {"owner": tmp_path / "owner.db", "app": tmp_path / "app.db"}
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value.format(**paths))
    cfg = _config("")
    command.upgrade(cfg, "head")
    assert paths["owner"].exists() and not paths["app"].exists()


def test_a_failed_migration_does_not_print_the_password():
    env = {**os.environ, "MIGRATION_DATABASE_URL": "postgresql://u:s3ntinel-pw@127.0.0.1:1/none"}
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0 and "s3ntinel-pw" not in done.stdout + done.stderr
