"""The databases that most Postgres tests use are copies of a migrated one (tests/pg.py). A copy must
be what the migrations make, and must leave nothing behind."""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests import pg
from tests.pg import drop_everything, empty_database, needs_postgres, own_database
from tests.test_migrations import _config

pytestmark = needs_postgres

# What row level security and the role inbox_app rest on, and the rest of the schema.
CATALOG = {
    "columns": "SELECT table_name, column_name, data_type, is_nullable, column_default"
    " FROM information_schema.columns WHERE table_schema = 'public'",
    "tables": "SELECT relname, relkind, relrowsecurity, relforcerowsecurity, relacl::text,"
    " relowner::regrole::text FROM pg_class WHERE relnamespace = 'public'::regnamespace",
    "policies": "SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check"
    " FROM pg_policies",
    "constraints": "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint"
    " WHERE connamespace = 'public'::regnamespace",
    "indexes": "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'",
    "schema": "SELECT nspacl::text FROM pg_namespace WHERE nspname = 'public'",
    "default privileges": "SELECT defaclrole::regrole::text, defaclobjtype, defaclacl::text"
    " FROM pg_default_acl",
    "the function": "SELECT prosrc, prosecdef, proconfig::text, proacl::text FROM pg_proc"
    " WHERE proname = 'create_own_org'",
    "extensions": "SELECT extname, extversion FROM pg_extension",
    "version": "SELECT version_num FROM alembic_version",
}


def _catalog(engine) -> dict[str, list[tuple]]:
    with engine.connect() as conn:
        return {k: sorted((tuple(r) for r in conn.execute(text(q))), key=repr) for k, q in CATALOG.items()}


def _databases() -> set[str]:
    engine = create_engine(pg.URL)
    with engine.connect() as conn:
        names = set(conn.scalars(text("SELECT datname FROM pg_database")))
    engine.dispose()
    return names


def test_a_copy_is_what_the_migrations_make(migrated_db):
    real = empty_database()
    try:
        command.upgrade(_config(pg.URL.replace("%", "%%")), "head")
        expected = _catalog(real)
        assert all(expected.values())
        assert _catalog(migrated_db) == expected
    finally:
        drop_everything(real)
        real.dispose()


@pytest.mark.parametrize("round_", range(2))
def test_every_test_gets_a_copy_of_its_own(migrated_db, round_):
    with migrated_db.begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM orgs")) == 0
        conn.execute(text("INSERT INTO orgs (org_id, name, created_at) VALUES ('acme', 'Acme', now())"))


def test_a_database_goes_even_when_the_test_fails_with_a_connection_open():
    before = _databases()
    with pytest.raises(ZeroDivisionError), own_database("gone") as engine:
        name = engine.url.database
        assert _databases() == before | {name} and name.startswith(make_url(pg.URL).database)
        left_open = create_engine(engine.url).connect()
        left_open.execute(text("SELECT 1"))
        raise ZeroDivisionError
    assert _databases() == before
    left_open.invalidate()


def test_a_name_that_postgres_would_cut_short_is_refused(monkeypatch):
    monkeypatch.setattr(pg, "URL", make_url(pg.URL).set(database="d" * 60).render_as_string(False))
    with pytest.raises(AssertionError, match="cut this name short"), own_database("copy"):
        pass
