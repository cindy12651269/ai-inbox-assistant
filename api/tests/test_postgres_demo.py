"""The demo's lock and its delete on a real Postgres."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.base import Base
from app.db.models import AuditLog
from app.db.session import make_sessionmaker
from app.domain.demo import Refusal
from app.services import demo
from tests.demo_factories import NOW, audit_ids, fill_org, org_rows
from tests.pg import drop_everything, empty_database, needs_postgres
from tests.test_demo import LIMITS, TTL

pytestmark = needs_postgres


@pytest.fixture
def sessions():
    engine = empty_database()
    Base.metadata.create_all(engine)
    yield make_sessionmaker(engine)
    drop_everything(engine)
    engine.dispose()


def test_visitors_arriving_together_cannot_pass_the_cap(sessions):
    limits = replace(LIMITS, daily_emails=3, minute_tokens=1_000_000)

    def one(i):
        with sessions() as s:
            return demo.reserve(s, ip_hash=str(i), now=NOW, limits=limits)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(one, range(16)))
    assert sum(not isinstance(r, Refusal) for r in results) == 3


def test_expiry_deletes_only_the_visitor(sessions):
    with sessions() as s:
        fill_org(s, "acme")
        normal, rows = audit_ids(s), org_rows(s, "acme")
        visitor = demo.create_session(s, now=NOW, ttl=TTL)
        fill_org(s, visitor)
        assert demo.purge_expired(s, now=NOW + TTL + timedelta(hours=1)) == 1
        assert audit_ids(s) == normal and org_rows(s, "acme") == rows
        assert set(org_rows(s, visitor).values()) == {0}


def test_two_purges_at_once_delete_each_visitor_once(sessions):
    with sessions() as s:
        for _ in range(5):
            fill_org(s, demo.create_session(s, now=NOW, ttl=TTL))

    def sweep(_):
        with sessions() as s:
            return demo.purge_expired(s, now=NOW + TTL + timedelta(hours=1))

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(sweep, range(4))) == 5
    with sessions() as s:
        assert s.scalars(select(AuditLog).where(AuditLog.action == "demo.purge_failed")).all() == []
