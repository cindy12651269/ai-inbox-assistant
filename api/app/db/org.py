"""Which org a database session is working for (task 2.2, ADR 0025).

The org is kept on the SQLAlchemy session and given to Postgres as the transaction-local setting
`app.org_id` at the start of every transaction, so it is set again after each commit or rollback
and Postgres drops it before the pooled connection is used again. Nothing is sent to SQLite.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session

ORG_KEY = "org_id"
# `true`: local to the transaction. Never a plain SET, which would stay on the pooled connection.
_SET = text("SELECT set_config('app.org_id', :org, true)")


def bound_org(session: Session) -> str | None:
    return session.info.get(ORG_KEY)


def bind_org(session: Session, org_id: str) -> None:
    """Work for `org_id` from now on, including in a transaction that is already open."""
    if not org_id:
        raise ValueError("cannot bind an empty org")
    _switch(session, org_id)


@contextmanager
def org_scope(session: Session, org_id: str) -> Iterator[None]:
    """Work for `org_id` inside the block, then for whatever was bound before. If the block fails,
    the session is rolled back: its uncommitted work belonged to the block's org."""
    previous = bound_org(session)
    bind_org(session, org_id)
    try:
        yield
    except BaseException:
        session.rollback()
        raise
    finally:
        _switch(session, previous)


def _switch(session: Session, org_id: str | None) -> None:
    postgres = session.in_transaction() and session.get_bind().dialect.name == "postgresql"
    if postgres:
        session.flush()  # what is pending belongs to the org bound until now
    if org_id is None:
        session.info.pop(ORG_KEY, None)
    else:
        session.info[ORG_KEY] = org_id
    if postgres:
        session.execute(_SET, {"org": org_id or ""})


@event.listens_for(Session, "after_begin")
def _set_on_begin(session: Session, _transaction, connection: Connection) -> None:
    org_id = bound_org(session)
    if org_id is not None and connection.dialect.name == "postgresql":
        connection.execute(_SET, {"org": org_id})
