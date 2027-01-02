from __future__ import annotations

import os

import pytest

pytest.importorskip("sqlalchemy")

# Hypothesis profiles: a quick default for local runs and the Stop hook, a thorough one for CI.
# Select with HYPOTHESIS_PROFILE=ci (the CI workflow does).
from hypothesis import settings as _hyp_settings  # noqa: E402

_hyp_settings.register_profile("dev", max_examples=25)
_hyp_settings.register_profile("ci", max_examples=100)
_hyp_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

from sqlalchemy import create_engine, event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db import models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402
from app.db.session import make_sessionmaker  # noqa: E402
from app.mail.fake import FakeMailProvider  # noqa: E402
from tests.pg import address, needs_postgres, own_database  # noqa: E402


def _sqlite_engine(url: str = "sqlite+pysqlite:///:memory:", begin: str = "BEGIN"):
    """In-memory by default. For concurrency tests pass a file URL and `BEGIN IMMEDIATE`: each
    transaction then takes the write lock up front and waits for it, as Postgres waits on a row
    lock, instead of failing with "database is locked" when two writers race."""
    if url.endswith(":memory:"):
        # The API tests' TestClient runs handlers in another thread on the same connection.
        engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        engine = create_engine(url, connect_args={"timeout": 30})

    # pysqlite's own transaction handling breaks SAVEPOINT; let SQLAlchemy drive it.
    @event.listens_for(engine, "connect")
    def _connect(dbapi_conn, _record):
        dbapi_conn.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql(begin)

    return engine


LLM_ENV = (
    "LLM_PROVIDER",
    "LLM_TIMEOUT_SECONDS",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "OPENAI_BASE_URL",
    "OPENAI_INPUT_USD_PER_MTOK",
    "OPENAI_OUTPUT_USD_PER_MTOK",
    "OLLAMA_BASE_URL",
    "OLLAMA_MODEL",
    "OLLAMA_VISION_MODEL",
    "EMBEDDING_PROVIDER",
    "OLLAMA_EMBEDDING_MODEL",
    "SLACK_WEBHOOK_URL",
    "APP_BASE_URL",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "STRIPE_PRICE_PRO",
)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Any real connection attempt fails the test: providers are tested over mock transports."""
    import socket

    def refuse(*args, **kwargs):
        raise RuntimeError("network access in tests is not allowed")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def _no_llm_env(monkeypatch):
    """A developer's shell may export real LLM settings: tests must never pick them up."""
    for name in LLM_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def engine():
    engine = _sqlite_engine()
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _migrate(engine) -> None:
    from alembic import command

    from tests.test_migrations import _config

    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    command.upgrade(_config(address(engine).replace("%", "%%")), "head")


@pytest.fixture(scope="session")
def _migrated_template():
    """The name of a database that went through every migration, once per test process."""
    with own_database("template") as engine:
        _migrate(engine)
        engine.dispose()  # a database with an open connection cannot be copied
        yield engine.url.database


@pytest.fixture
def migrated_db(request):
    """The owner's engine on a database of this test's own, as the migrations leave it: tables,
    policies, grants and the function. Its address is `address(engine)`, not TEST_DATABASE_URL.
    A test marked `real_migrations` gets one that ran them itself and not a copy."""
    if request.node.get_closest_marker("real_migrations"):
        with own_database("real") as engine:
            _migrate(engine)
            yield engine
        return
    with own_database("copy", template=request.getfixturevalue("_migrated_template")) as engine:
        yield engine


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def app_db(request):
    """(the app's session factory, the owner's). On Postgres the app connects as inbox_app, so
    everything it reads and writes is under row level security; tests seed through the owner."""
    if request.param == "sqlite":
        factory = make_sessionmaker(request.getfixturevalue("engine"))
        yield factory, factory
        return
    owner = request.getfixturevalue("migrated_db")
    with owner.begin() as conn:
        conn.execute(text("ALTER ROLE inbox_app LOGIN PASSWORD 'test-only-password'"))
    app_engine = create_engine(owner.url.set(username="inbox_app", password="test-only-password"))
    yield make_sessionmaker(app_engine), make_sessionmaker(owner)
    app_engine.dispose()


@pytest.fixture
def session(engine):
    factory = make_sessionmaker(engine)
    with factory() as s:
        yield s


@pytest.fixture
def fake_provider() -> FakeMailProvider:
    return FakeMailProvider()


def new_session(engine) -> Session:
    return make_sessionmaker(engine)()
