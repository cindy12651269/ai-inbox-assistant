"""Usage endpoint and eval numbers (task 2.4, ADR 0028). Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.cli import eval_summary
from app.config import Settings
from app.db.audit import record
from app.db.models import Usage
from app.db.org import bind_org
from app.domain.usage import Group, month_bounds, total
from app.main import create_app
from tests.factories import NOW, ORG, OTHER_ORG, add_draft
from tests.signin import BEN, Keys, add_test_members, bearer, client_for

MONTH = NOW.strftime("%Y-%m")
START, END = month_bounds(MONTH)


def test_a_month_ends_where_the_next_one_starts():
    assert month_bounds("2026-12") == (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    assert month_bounds("2028-02")[1] == datetime(2028, 3, 1, tzinfo=UTC)


def _group(**values) -> Group:
    defaults = dict(day="2026-12-01", model="m", kind="llm", calls=1, failed=0, tokens=10)
    defaults |= dict(unknown_tokens=0, cost_usd=Decimal("0"), unknown_cost=0, max_cost_usd=Decimal("0"))
    return Group(**defaults | values)


def test_unknown_is_never_added_as_zero():
    unknown = _group(tokens=None, unknown_tokens=1, cost_usd=None, unknown_cost=1, max_cost_usd=None)
    alone = total([unknown])
    assert (alone.cost_usd, alone.tokens, alone.unknown_cost_calls, alone.free) == (None, None, 1, False)
    paid = _group(cost_usd=Decimal("0.5"), max_cost_usd=Decimal("0.5"))
    mixed = total([unknown, paid])
    assert (mixed.cost_usd, mixed.tokens, mixed.unknown_cost_calls) == (Decimal("0.5"), 10, 1)
    assert not mixed.free
    assert total([_group()]).free
    empty = total([])
    assert (empty.calls, empty.cost_usd, empty.tokens, empty.free) == (0, Decimal("0"), 0, False)


def test_the_committed_eval_numbers_match_the_saved_results():
    """If this fails after a new recording: python -m app.cli.eval_summary"""
    assert eval_summary.OUT.read_text() == eval_summary.build()


@pytest.fixture
def world(app_db):
    """Ana in ORG, Ben in OTHER_ORG. On Postgres the app connects as inbox_app."""
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    return client_for(factory, Keys()), owner


def _call(owner, at, *, org=ORG, action="llm.call", model="paid-model", tokens=100, cost="0.002", valid=True):
    with owner() as s:
        bind_org(s, org)
        row = record(
            s,
            actor="agent:triage",
            action=action,
            entity="message:x",
            model=model,
            tokens=tokens,
            cost_usd=None if cost is None else Decimal(cost),
            payload={"error": "canary-error-text jane@example.com"},
            refs={"valid": valid},
        )
        row.created_at = at
        s.commit()


def _count(owner, org=ORG, period=MONTH):
    with owner() as s:
        bind_org(s, org)
        message_id = add_draft(s, org_id=org, contact=False).message_id
        s.add(Usage(org_id=org, message_id=message_id, period=period))
        s.commit()


def _get(client, month=MONTH, **kwargs):
    response = client.get(
        "/usage", params={"month": month} if month else {}, **{"headers": bearer()} | kwargs
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_totals_by_model_and_by_day(world):
    client, owner = world
    _count(owner)
    _call(owner, START + timedelta(hours=1))
    _call(owner, START + timedelta(hours=2), cost=None, tokens=None, valid=False)
    _call(owner, START + timedelta(days=1), action="embedding.call", model="local-embed", tokens=7, cost="0")
    body = _get(client)
    assert (body["month"], body["current_month"], body["messages"], body["cap"]) == (MONTH, MONTH, 1, 50)
    assert body["totals"] == {
        "calls": 3,
        "failed": 1,
        "tokens": 107,
        "unknown_token_calls": 1,
        "cost_usd": 0.002,
        "unknown_cost_calls": 1,
        "free": False,
    }
    models = {m["model"]: m for m in body["by_model"]}
    assert (models["local-embed"]["kind"], models["local-embed"]["free"]) == ("embedding", True)
    assert (models["paid-model"]["kind"], models["paid-model"]["free"]) == ("llm", False)
    assert [(d["day"], d["calls"]) for d in body["by_day"]] == [(f"{MONTH}-01", 2), (f"{MONTH}-02", 1)]
    for leaked in ("canary", "jane@", "message:x", "agent:triage"):
        assert leaked not in str(body)
    assert {n["suite"] for n in body["evals"]} == {"classification", "retrieval", "citation", "documents"}


def test_a_month_holds_its_first_and_last_moment_in_utc_and_nothing_else(world):
    client, owner = world
    tick = timedelta(microseconds=1)
    for at in (START - tick, START, END - tick, END):
        _call(owner, at)
    body = _get(client)
    assert body["totals"]["calls"] == 2
    assert [d["day"] for d in body["by_day"]] == [f"{MONTH}-01", (END - tick).strftime("%Y-%m-%d")]


def test_an_org_with_nothing_gets_zeros(world):
    client, _ = world
    body = _get(client, month=None)
    assert (body["month"], body["messages"], body["by_model"], body["by_day"]) == (MONTH, 0, [], [])
    assert (body["totals"]["calls"], body["totals"]["cost_usd"]) == (0, 0)


def test_another_orgs_rows_are_not_counted(world):
    client, owner = world
    _count(owner, org=OTHER_ORG)
    _call(owner, START, org=OTHER_ORG, model="their-model")
    mine = _get(client)
    assert (mine["messages"], mine["totals"]["calls"]) == (0, 0)
    assert "their-model" not in str(mine)
    theirs = _get(client, headers=bearer(BEN))
    assert (theirs["messages"], theirs["totals"]["calls"]) == (1, 1)


def test_no_token_is_401(world):
    client, _ = world
    assert client.get("/usage").status_code == 401


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "1999-12", "2026-12-01", "all", "２０２６-12"])
def test_only_one_whole_month_can_be_asked_for(world, month):
    client, _ = world
    assert client.get("/usage", params={"month": month}, headers=bearer()).status_code == 422


def test_the_demo_has_no_usage_endpoint():
    demo = create_app(Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": "s" * 32}))
    assert "/usage" not in demo.openapi()["paths"]
    assert "/usage" in create_app(Settings.from_env({})).openapi()["paths"]
