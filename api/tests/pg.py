"""Shared setup for the tests that need a real Postgres with pgvector.

They run when TEST_DATABASE_URL names a disposable database (tables are created and dropped). CI
also sets REQUIRE_POSTGRES, so that a missing database fails them instead of skipping them.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text

from app.db import models  # noqa: F401
from app.db.base import Base

URL = os.environ.get("TEST_DATABASE_URL")
needs_postgres = pytest.mark.skipif(
    not URL and not os.environ.get("REQUIRE_POSTGRES"), reason="TEST_DATABASE_URL not set"
)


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
