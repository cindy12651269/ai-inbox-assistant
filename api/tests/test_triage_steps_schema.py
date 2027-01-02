"""Migration 0015 (task 2.6) on a real Postgres: what `inbox_app` can do with `triage_steps`,
and that going up and down leaves everything else as it was."""

from __future__ import annotations

import secrets
import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.db.models import Message, TriageStep
from app.db.org import bind_org
from app.db.session import make_sessionmaker
from tests.demo_factories import fill_org
from tests.pg import URL, drop_everything, empty_database, needs_postgres
from tests.test_migrations import _config

A, B = "acme", "globex"


@pytest.fixture
def database():
    """(owner engine, alembic config, engine of the same database as inbox_app), with one message
    and one step row for each org."""
    owner = empty_database()
    cfg = _config(URL.replace("%", "%%"))
    command.upgrade(cfg, "head")
    password = secrets.token_urlsafe(24)  # a throwaway role on a throwaway server
    with owner.begin() as conn:
        conn.execute(text(f"ALTER ROLE inbox_app LOGIN PASSWORD '{password}'"))
    with make_sessionmaker(owner)() as session:
        for org in (A, B):
            fill_org(session, org)
    url = make_url(URL).set(username="inbox_app", password=password)
    app = create_engine(url.render_as_string(hide_password=False))
    yield owner, cfg, app
    app.dispose()
    drop_everything(owner)
    owner.dispose()


def _message(owner, org: str) -> uuid.UUID:
    with make_sessionmaker(owner)() as session:
        return session.scalars(select(Message.id).where(Message.org_id == org)).one()


def _rows(owner) -> list[tuple]:
    query = text("SELECT org_id, message_id, step, key_hash FROM triage_steps ORDER BY org_id, step")
    with owner.connect() as conn:
        return [tuple(r) for r in conn.execute(query)]


def _step(org: str, message_id: uuid.UUID, step: str = "urgency", key: str = "1" * 64) -> TriageStep:
    return TriageStep(org_id=org, message_id=message_id, step=step, key_hash=key, output={}, model="m")


@needs_postgres
def test_the_app_writes_replaces_and_deletes_its_own_org_s_steps(database):
    owner, _, app = database
    message = _message(owner, A)
    with make_sessionmaker(app)() as session:
        bind_org(session, A)
        session.add(_step(A, message))
        session.commit()
        row = session.get(TriageStep, (A, message, "urgency"))
        row.key_hash = "2" * 64
        session.commit()
        assert session.get(TriageStep, (A, message, "urgency")).key_hash == "2" * 64
        session.delete(row)
        session.commit()
        assert session.get(TriageStep, (A, message, "urgency")) is None


@needs_postgres
def test_another_org_cannot_reach_a_row_by_its_message_id(database):
    owner, _, app = database
    theirs, before = _message(owner, A), _rows(owner)
    by_id = {"m": theirs}
    with make_sessionmaker(app)() as session:
        bind_org(session, B)
        assert session.get(TriageStep, (A, theirs, "classify")) is None
        query = text("SELECT count(*) FROM triage_steps WHERE message_id = :m")
        assert session.execute(query, by_id).scalar_one() == 0
        for statement in (
            "UPDATE triage_steps SET key_hash = repeat('f', 64) WHERE message_id = :m",
            "DELETE FROM triage_steps WHERE message_id = :m",
        ):
            assert session.execute(text(statement), by_id).rowcount == 0
        session.commit()
    assert _rows(owner) == before


@needs_postgres
@pytest.mark.parametrize(
    "org, error",
    [
        (A, "row-level security"),  # writing as the other org
        (B, "fk_triage_steps_message_org"),  # own org, the other org's message
    ],
)
def test_another_org_cannot_add_a_row_for_a_message(database, org, error):
    owner, _, app = database
    theirs, before = _message(owner, A), _rows(owner)
    with make_sessionmaker(app)() as session:
        bind_org(session, B)
        session.add(_step(org, theirs))
        with pytest.raises(DBAPIError, match=error):
            session.commit()
    assert _rows(owner) == before


@needs_postgres
@pytest.mark.parametrize(
    "step, key, error",
    [("guardrail", "1" * 64, "ck_triage_steps_step_valid"), ("draft", "1", "key_hash_length")],
)
def test_bad_rows_are_refused(database, step, key, error):
    owner, _, app = database
    with make_sessionmaker(app)() as session:
        bind_org(session, A)
        session.add(_step(A, _message(owner, A), step, key))
        with pytest.raises(DBAPIError, match=error):
            session.commit()


def _grants(owner) -> set[tuple[str, str]]:
    query = text(
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants"
        " WHERE grantee = 'inbox_app'"
    )
    with owner.connect() as conn:
        return {tuple(r) for r in conn.execute(query)}


@needs_postgres
def test_down_drops_only_the_steps_and_up_adds_only_their_grants(database):
    owner, cfg, _ = database
    grants, message = _grants(owner), _message(owner, A)
    command.downgrade(cfg, "0014")  # with rows in the table: they are only model calls to repeat
    assert "triage_steps" not in inspect(owner).get_table_names()
    older = _grants(owner)
    newer = {"triage_steps", "org_automation", "send_workers", "extraction_deliveries"}
    newer |= {"notice_settings", "notices", "crm_syncs", "invoices"}
    assert older == {g for g in grants if g[0] not in newer}
    assert _message(owner, A) == message
    command.upgrade(cfg, "head")
    assert _grants(owner) == grants
    assert {p for t, p in grants - older} == {"SELECT", "INSERT", "UPDATE", "DELETE"}
    assert _rows(owner) == []
