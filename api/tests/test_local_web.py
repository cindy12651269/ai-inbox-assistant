"""The local start script of the web app (task 2.1): it stays on its own local database."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url

from app.cli import local_web
from app.db.models import Extraction, Member, Message
from app.db.org import bind_org, bind_user
from app.db.role_check import require_safe_role
from app.db.session import make_sessionmaker
from tests.pg import URL as PG_URL
from tests.pg import needs_postgres

USER = uuid.uuid4()


def test_the_defaults_are_the_compose_database_on_this_machine():
    server = local_web.Server()
    assert (server.host, server.port, local_web.DATABASE) == ("127.0.0.1", 5432, "inbox_web")


def test_nothing_in_the_shell_can_point_the_api_elsewhere(monkeypatch):
    for name in ("DATABASE_URL", "MIGRATION_DATABASE_URL", "OPENAI_API_KEY", "SLACK_WEBHOOK_URL"):
        monkeypatch.setenv(name, "from-the-shell")
    assert "from-the-shell" not in local_web.base_env().values()


@pytest.mark.parametrize(
    "url, user",
    [("http://x.supabase.co", str(USER)), ("", str(USER)), ("https://x.supabase.co", "ana")],
)
def test_bad_answers_are_refused(url, user):
    with pytest.raises(SystemExit):
        local_web.parse_inputs(url, user)


@needs_postgres
def test_prepare_seeds_keeps_and_resets_its_own_database():
    pg = make_url(PG_URL)
    server = local_web.Server(pg.host, pg.port or 5432, pg.username, pg.password)
    database = "inbox_web_test"

    def run(reset: bool = False) -> tuple[int, int, int]:
        """(messages, members, extractions) as the API's own role sees them."""
        env = local_web.prepare(server, "https://x.supabase.co", USER, reset=reset, database=database)
        assert env["MAIL_PROVIDER"] == "fake" and env["LLM_PROVIDER"] == "baseline"
        assert "MIGRATION_DATABASE_URL" not in env
        url = env["DATABASE_URL"]
        assert make_url(url).username == "inbox_app" and make_url(url).database == database
        require_safe_role(url)
        engine = create_engine(url)
        with make_sessionmaker(engine)() as s:
            bind_user(s, USER)
            bind_org(s, local_web.ORG)
            counts = (
                s.scalar(select(func.count()).select_from(Message)),
                s.scalar(select(func.count()).select_from(Member)),
                s.scalar(select(func.count()).select_from(Extraction)),
            )
        engine.dispose()
        return counts

    def marker(statement: str):
        engine = create_engine(pg.set(database=database))
        with engine.begin() as conn:
            found = conn.execute(text(statement))
            value = found.scalar() if found.returns_rows else None
        engine.dispose()
        return value

    try:
        first = run(reset=True)
        assert first[0] > 0 and first[1] == 1 and first[2] > 0
        marker("CREATE TABLE kept (x int)")
        assert run() == first  # again: nothing doubled
        assert marker("SELECT to_regclass('kept') IS NOT NULL")
        assert run(reset=True) == first
        assert not marker("SELECT to_regclass('kept') IS NOT NULL")
    finally:
        with server.admin() as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
