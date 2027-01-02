"""The public demo's limits, cookies and expiry (ADR 0015)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.audit import record
from app.db.base import Base
from app.db.models import AuditLog, DemoSession, DemoUsage
from app.domain.demo import (
    CALLS_PER_EMAIL,
    Limits,
    Refusal,
    Usage,
    hash_address,
    read_visitor,
    refusal,
    sign_visitor,
)
from app.flow.state import LLM_CALLS_PER_RUN
from app.services import demo
from tests.demo_factories import NOW, audit_ids, fill_org, org_rows

SECRET = "s" * 32
TTL = timedelta(hours=24)
LIMITS = Limits(
    daily_emails=30,
    visitor_hourly_emails=5,
    daily_tokens=140_000,
    minute_tokens=8000,
    reserve_tokens=4000,
    daily_requests=1000,
)
IDLE = Usage(0, 0, 0, 0)


@pytest.mark.parametrize(
    "usage, expected",
    [
        (IDLE, None),
        (replace(IDLE, day_emails=29), None),
        (replace(IDLE, day_emails=30), Refusal.DAILY),
        (replace(IDLE, day_tokens=136_000), None),
        (replace(IDLE, day_tokens=136_001), Refusal.DAILY),
        (replace(IDLE, visitor_hour_emails=5), Refusal.VISITOR),
        (replace(IDLE, minute_tokens=4000), None),
        (replace(IDLE, minute_tokens=4001), Refusal.BUSY),
    ],
)
def test_refusal(usage, expected):
    assert refusal(usage, LIMITS) == expected


def test_a_cookie_is_only_read_with_its_own_signature():
    cookie = sign_visitor(SECRET, "abc")
    assert read_visitor(SECRET, cookie) == "abc"
    for forged in (cookie[:-1], cookie.replace("abc", "abd"), "abc", "abc.é", ""):
        assert read_visitor(SECRET, forged) is None
    assert read_visitor("t" * 32, cookie) is None


def test_an_address_is_stored_only_as_a_keyed_hash():
    assert hash_address(SECRET, "203.0.113.7") != hash_address("t" * 32, "203.0.113.7")
    assert "203.0.113.7" not in hash_address(SECRET, "203.0.113.7")
    assert len(hash_address(SECRET, "203.0.113.7")) == 64


def test_one_ipv6_network_is_one_visitor():
    one, other = hash_address(SECRET, "2001:db8:1:2::1"), hash_address(SECRET, "2001:db8:1:2:ffff::9")
    assert one == other != hash_address(SECRET, "2001:db8:1:3::1")


def take(session, ip="a", at=NOW, limits=LIMITS):
    return demo.reserve(session, ip_hash=ip, now=at, limits=limits)


def test_reservations_count_against_the_minute_until_settled(session):
    first, second = take(session), take(session, "b")
    assert take(session, "c") == Refusal.BUSY
    demo.settle(session, first, 1500)
    demo.settle(session, second, 1500)
    assert not isinstance(take(session, "c"), Refusal)


def test_the_daily_cap_and_visitor_limit_hold_over_time(session):
    limits = replace(LIMITS, daily_emails=7)
    for i in range(5):
        assert not isinstance(take(session, at=NOW + timedelta(minutes=2 * i), limits=limits), Refusal)
    later = NOW + timedelta(minutes=30)
    assert take(session, at=later, limits=limits) == Refusal.VISITOR
    for i in range(2):
        assert not isinstance(take(session, "b", later + timedelta(minutes=2 * i), limits), Refusal)
    assert take(session, "c", later + timedelta(minutes=10), limits) == Refusal.DAILY
    assert not isinstance(take(session, "c", later + timedelta(days=1), limits), Refusal)


def test_the_daily_token_budget_stops_before_the_email_cap(session):
    first = take(session)
    demo.settle(session, first, 137_000)
    assert take(session, "b", NOW + timedelta(minutes=5)) == Refusal.DAILY


def test_expiry_deletes_the_visitor_and_leaves_a_normal_org_alone(session):
    fill_org(session, "acme")
    fill_org(session, "demo")
    normal = audit_ids(session)
    before = {org: org_rows(session, org) for org in ("acme", "demo")}
    visitor = demo.create_session(session, now=NOW, ttl=TTL)
    fill_org(session, visitor)
    assert audit_ids(session) - normal

    assert demo.purge_expired(session, now=NOW + TTL + demo.PURGE_GRACE) == 1

    assert set(org_rows(session, visitor).values()) == {0}
    assert audit_ids(session) == normal
    assert {org: org_rows(session, org) for org in ("acme", "demo")} == before
    [purge] = session.scalars(select(AuditLog).where(AuditLog.action == "demo.purge"))
    assert purge.payload["audit_log"] == 9 and purge.payload["messages"] == 1
    assert visitor not in str(purge.payload)


def test_rows_written_after_a_purge_are_swept_later_and_the_session_row_goes_last(session):
    visitor = demo.create_session(session, now=NOW, ttl=TTL)
    after = NOW + TTL + demo.PURGE_GRACE
    assert demo.purge_expired(session, now=after) == 1
    assert demo.purge_expired(session, now=after) == 0
    record(session, actor="t", action="llm.call", entity="message:late", refs={"org_id": visitor})
    session.commit()

    assert demo.purge_expired(session, now=after + timedelta(hours=1)) == 1
    assert session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")).all() == []
    assert session.get(DemoSession, visitor) is not None
    demo.purge_expired(session, now=NOW + TTL + demo.SESSION_RETENTION)
    assert session.get(DemoSession, visitor) is None


def test_one_visitor_that_fails_does_not_stop_the_others(session, monkeypatch):
    visitors = [demo.create_session(session, now=NOW, ttl=TTL) for _ in range(3)]
    real = demo.purge_org

    def flaky(s, org_id, **kwargs):
        if org_id == visitors[0]:
            raise RuntimeError("boom")
        return real(s, org_id, **kwargs)

    monkeypatch.setattr(demo, "purge_org", flaky)
    assert demo.purge_expired(session, now=NOW + TTL + demo.PURGE_GRACE) == 2
    [failed] = session.scalars(select(AuditLog).where(AuditLog.action == "demo.purge_failed"))
    assert failed.payload == {"error": "RuntimeError"}


def test_demo_state_changes_are_audited_without_a_visitor_link(session):
    usage_id = take(session, "ip-hash")
    demo.settle(session, usage_id, 1234)
    rows = session.scalars(select(AuditLog).order_by(AuditLog.created_at)).all()
    assert [r.action for r in rows] == ["demo.reserve", "demo.settle"]
    assert rows[1].payload == {"usage_id": str(usage_id), "tokens": 1234}
    assert "ip-hash" not in str([r.payload for r in rows])


def test_every_org_table_is_covered_by_expiry():
    with_org = {name for name, table in Base.metadata.tables.items() if "org_id" in table.columns}
    # Billing rows belong to a row in `orgs`, which a demo visitor never has (ADR 0027).
    # The demo cannot pause: it has no route for it (ADR 0039), and it runs no send worker.
    # Nor does it push extractions (ADR 0042), sync a CRM (ADR 0046) or make invoices (ADR 0048), and
    # its visitors are no members (ADR 0047).
    never_a_visitors = {"usage", "subscriptions", "stripe_events", "org_automation", "send_workers"}
    never_a_visitors |= {"extraction_deliveries", "crm_syncs", "invoices", "notice_settings", "notices"}
    assert with_org - {"demo_sessions", "audit_log", "orgs", "members"} - never_a_visitors == {
        model.__tablename__ for model, _ in demo._ORG_TABLES
    }


@pytest.mark.parametrize("org_id", ["acme", "demo", "00000000-0000-0000-0000-000000000000", "", "%"])
def test_the_delete_refuses_any_org_that_is_not_a_demo_session(session, org_id):
    fill_org(session, org_id)
    before, rows = audit_ids(session), org_rows(session, org_id)
    with pytest.raises(demo.NotADemoOrg):
        demo.purge_org(session, org_id, now=NOW + TTL * 100)
    session.commit()
    assert audit_ids(session) == before and org_rows(session, org_id) == rows


def test_a_live_visitor_is_not_deleted(session):
    visitor = demo.create_session(session, now=NOW, ttl=TTL)
    fill_org(session, visitor)
    rows = org_rows(session, visitor)
    with pytest.raises(demo.NotADemoOrg):
        demo.purge_org(session, visitor, now=NOW + TTL - timedelta(seconds=1))
    assert demo.purge_expired(session, now=NOW + TTL + demo.PURGE_GRACE - timedelta(seconds=1)) == 0
    assert org_rows(session, visitor) == rows
    assert demo.is_active(session, visitor, now=NOW)
    assert not demo.is_active(session, visitor, now=NOW + TTL)


def test_old_usage_rows_are_dropped(session):
    take(session)
    demo.purge_expired(session, now=NOW + timedelta(days=2))
    assert session.scalars(select(DemoUsage)).all() == []


def test_demo_settings_need_a_secret_and_bound_each_call():
    with pytest.raises(ValueError):
        Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": "short"})
    on = Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": SECRET})
    assert on.demo_daily_cap == 25 and on.llm_max_output_tokens == 1024 and SECRET not in repr(on)
    off = Settings.from_env({})
    assert not off.demo_mode and off.llm_max_output_tokens is None and off.llm_reasoning_effort is None
    with pytest.raises(ValueError):
        Settings.from_env({"DEMO_DAILY_CAP": "0"})


def test_the_default_limits_fit_the_free_tier():
    settings = Settings.from_env({})
    assert settings.demo_daily_cap * settings.demo_reserve_tokens <= settings.demo_tokens_per_day
    assert settings.demo_tokens_per_minute < 8_000
    assert 2 * settings.demo_reserve_tokens <= settings.demo_tokens_per_minute


def test_the_default_limits_accept_at_most_three_emails_a_minute():
    """Three model calls an email, and Groq's free tier allows 10 requests a minute (ADR 0015)."""
    s = Settings.from_env({})
    limits = Limits(
        s.demo_daily_cap,
        s.demo_visitor_hourly_cap,
        s.demo_tokens_per_day,
        s.demo_tokens_per_minute,
        s.demo_reserve_tokens,
        s.demo_requests_per_day,
    )
    cheapest = 1_428  # the smallest measured email
    assert refusal(Usage(2, 2 * cheapest, 2 * cheapest, 0), limits) is None
    assert refusal(Usage(3, 3 * cheapest, 3 * cheapest, 0), limits) is Refusal.BUSY


def test_requests_a_day_are_guarded_even_with_a_higher_email_cap():
    assert CALLS_PER_EMAIL == LLM_CALLS_PER_RUN - 1  # the fourth is the local query embedding
    limits = replace(LIMITS, daily_emails=1000, daily_requests=75)
    assert refusal(replace(IDLE, day_emails=24), limits) is None
    assert refusal(replace(IDLE, day_emails=25), limits) is Refusal.DAILY


def test_the_default_day_fits_the_request_limit():
    s = Settings.from_env({})
    assert s.demo_daily_cap * CALLS_PER_EMAIL <= s.demo_requests_per_day <= 75
