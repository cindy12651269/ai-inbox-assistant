"""The org of a session (task 2.2, ADR 0025): the Postgres setting behind it, the audit rows that
must carry it, and that the app's entry points bind it before they write."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event, select, text

from app.db.audit import SYSTEM_ACTIONS, AuditOrgError, record
from app.db.audit_backfill import SYSTEM_ACTIONS as BACKFILL_SYSTEM_ACTIONS
from app.db.models import AuditLog
from app.db.org import bind_org, bound_org, org_scope
from app.db.session import make_sessionmaker
from tests.pg import URL, needs_postgres

SETTING = text("SELECT NULLIF(current_setting('app.org_id', true), '')")
BACKEND = text("SELECT pg_backend_pid()")


@pytest.fixture
def pooled():
    """One pooled connection, so that every session gets the same one."""
    engine = create_engine(URL, pool_size=1, max_overflow=0)
    yield make_sessionmaker(engine)
    engine.dispose()


@needs_postgres
def test_the_setting_is_given_again_after_every_commit_and_rollback(pooled):
    with pooled() as session:
        bind_org(session, "acme")
        assert session.scalar(SETTING) == "acme"
        session.commit()
        assert session.scalar(SETTING) == "acme"
        session.rollback()
        assert session.scalar(SETTING) == "acme"


@needs_postgres
def test_a_reused_pooled_connection_carries_no_org(pooled):
    for end in ("commit", "rollback", "close"):
        with pooled() as session:
            bind_org(session, "acme")
            backend = session.scalar(BACKEND)
            assert session.scalar(SETTING) == "acme"
            if end != "close":
                getattr(session, end)()
        with pooled() as session:
            assert session.scalar(BACKEND) == backend
            assert session.scalar(SETTING) is None, end


@needs_postgres
def test_binding_inside_an_open_transaction_and_scopes(pooled):
    with pooled() as session:
        assert session.scalar(SETTING) is None
        bind_org(session, "acme")  # the transaction is already open
        assert session.scalar(SETTING) == "acme"
        with org_scope(session, "globex"):
            assert session.scalar(SETTING) == "globex"
            session.commit()
            assert session.scalar(SETTING) == "globex"
        assert bound_org(session) == "acme" and session.scalar(SETTING) == "acme"
        with pytest.raises(KeyError), org_scope(session, "globex"):
            raise KeyError
        assert session.scalar(SETTING) == "acme"
    with pooled() as session:
        with org_scope(session, "acme"):
            session.scalar(SETTING)
        assert bound_org(session) is None and session.scalar(SETTING) is None


def test_nothing_is_sent_to_sqlite(engine, session):
    statements = []
    event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    bind_org(session, "acme")
    session.scalars(select(AuditLog)).all()
    with org_scope(session, "globex"):
        session.commit()
        session.scalars(select(AuditLog)).all()
    assert statements and not [s for s in statements if "set_config" in s]


def test_an_empty_org_cannot_be_bound(session):
    with pytest.raises(ValueError):
        bind_org(session, "")


def _record(session, action="x", **kwargs):
    return record(session, actor="a", action=action, entity="y", **kwargs)


def test_the_row_takes_the_org_from_refs_or_the_session(session):
    assert _record(session, refs={"org_id": "acme"}).org_id == "acme"
    bind_org(session, "acme")
    assert _record(session).org_id == "acme"
    assert _record(session, refs={"org_id": "acme"}).org_id == "acme"


def test_a_row_without_an_org_or_with_another_orgs_is_refused(session):
    with pytest.raises(AuditOrgError, match="no org"):
        _record(session)
    bind_org(session, "acme")
    with pytest.raises(AuditOrgError, match="another org"):
        _record(session, refs={"org_id": "globex"})
    assert not session.new  # nothing half-written


@pytest.mark.parametrize("action", sorted(SYSTEM_ACTIONS))
def test_system_actions_write_no_org_and_must_say_so(session, action):
    bind_org(session, "acme")
    assert _record(session, action, system=True).org_id is None
    with pytest.raises(AuditOrgError):
        _record(session, action)
    with pytest.raises(AuditOrgError):
        _record(session, action, system=True, refs={"org_id": "acme"})


def test_no_other_action_can_be_a_system_row(session):
    with pytest.raises(AuditOrgError):
        _record(session, "draft.approve", system=True)


def test_the_migration_and_the_app_agree_on_the_system_actions():
    assert (
        SYSTEM_ACTIONS
        == BACKFILL_SYSTEM_ACTIONS
        == {
            "demo.reserve",
            "demo.settle",
            "demo.purge",
            "demo.purge_failed",
        }
    )
