"""Shared setup for the tests that need a real Postgres with pgvector.

They run when TEST_DATABASE_URL names a disposable database (tables are created and dropped). CI
also sets REQUIRE_POSTGRES, so that a missing database fails them instead of skipping them.

Tests of the migrations and of the role inbox_app empty that database and migrate it themselves
(`empty_database`). The others get a fresh copy of a database that was migrated once (the fixture
`migrated_db`): two more databases on the same server, named after the test one and dropped again.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from app.db import models  # noqa: F401
from app.db.base import Base

URL = os.environ.get("TEST_DATABASE_URL")
needs_postgres = pytest.mark.skipif(
    not URL and not os.environ.get("REQUIRE_POSTGRES"), reason="TEST_DATABASE_URL not set"
)


def address(engine: Engine) -> str:
    """The engine's database address with its password, which SQLAlchemy hides by default."""
    return engine.url.render_as_string(hide_password=False)


@contextmanager
def own_database(suffix: str, template: str = "template1") -> Iterator[Engine]:
    """An engine on a new database, made as a copy of `template` and dropped at the end. What a
    killed run left behind under the same name goes first."""
    assert URL, "REQUIRE_POSTGRES is set but TEST_DATABASE_URL is not"
    name = f"{make_url(URL).database}__pytest_{suffix}"
    assert len(name.encode()) <= 63, "Postgres would cut this name short, and it could be another database"
    server = create_engine(URL, isolation_level="AUTOCOMMIT")
    quote = server.dialect.identifier_preparer.quote_identifier
    drop = text(f"DROP DATABASE IF EXISTS {quote(name)} WITH (FORCE)")
    engine = create_engine(make_url(URL).set(database=name))
    try:
        with server.connect() as conn:
            conn.execute(drop)
            conn.execute(text(f"CREATE DATABASE {quote(name)} TEMPLATE {quote(template)}"))
        yield engine
    finally:
        engine.dispose()
        with server.connect() as conn:
            conn.execute(drop)
        server.dispose()


def empty_database():
    """An engine on the test database with no tables and the `vector` extension present."""
    assert URL, "REQUIRE_POSTGRES is set but TEST_DATABASE_URL is not"
    engine = create_engine(URL)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    drop_everything(engine)
    return engine


def drop_everything(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        # A function has no table to go with (migration 0014).
        conn.execute(text("DROP FUNCTION IF EXISTS public.create_own_org(text)"))
        # Migration 0011's default privileges would outlive the tables and reach the next test's.
        if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'inbox_app'")).first():
            conn.execute(
                text("ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM inbox_app")
            )
