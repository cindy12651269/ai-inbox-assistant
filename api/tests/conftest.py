from __future__ import annotations

import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db import models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402
from app.db.session import make_sessionmaker  # noqa: E402
from app.mail.fake import FakeMailProvider  # noqa: E402


def _sqlite_engine():
    from sqlalchemy import create_engine

    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool)

    # pysqlite's own transaction handling breaks SAVEPOINT; let SQLAlchemy drive it.
    @event.listens_for(engine, "connect")
    def _connect(dbapi_conn, _record):
        dbapi_conn.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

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
