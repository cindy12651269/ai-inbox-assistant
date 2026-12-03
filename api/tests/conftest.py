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
