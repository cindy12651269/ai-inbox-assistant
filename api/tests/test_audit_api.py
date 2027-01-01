"""GET /audit (task 2.1): only the org's rows, and only allow-listed details. On Postgres the app
is under row level security (the `app_db` fixture)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.db.audit import record
from app.db.org import bind_org
from app.domain.audit_view import details
from app.services import orgs
from tests.factories import NOW
from tests.signin import ANA, BEN, Keys, bearer, client_for

SECRET = "never-shown"


@pytest.fixture
def trail(app_db):
    """A client over acme's three rows (oldest first: a model call, an approval, an action nobody
    has heard of), one globex row and one system row."""
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="", user_id=ANA, role="reviewer")
        orgs.add_member(s, org_id="globex", name="", user_id=BEN, role="reviewer")

    def write(org_id: str | None, minutes: int, **row):
        with owner() as s:
            if org_id:
                bind_org(s, org_id)
            added = record(s, **row, system=org_id is None)
            added.created_at = NOW + timedelta(days=30, minutes=minutes)
            s.commit()

    write(
        "acme",
        1,
        actor="system:triage",
        action="llm.call",
        entity="message:m1",
        model="model-1",
        tokens=30,
        cost_usd=Decimal("0.000012"),
        latency_ms=45,
        payload={"output": SECRET, "error": SECRET},
        refs={"valid": True, "input_tokens": 20, "step": "classify"},
    )
    write(
        "acme",
        2,
        actor="reviewer:ana",
        action="draft.approve",
        entity="draft:d1",
        payload={"reason": SECRET, "provider_message_id": SECRET},
        refs={"from_status": "pending", "to_status": "approved", "guardrail_flags": ["amount"]},
    )
    write(
        "acme",
        3,
        actor="system:new",
        action="made.up",
        entity="draft:d1",
        payload={"note": SECRET},
        refs={"status": "approved", "valid": True},
    )
    write("globex", 4, actor="system:triage", action="llm.call", entity="message:m2", refs={})
    write(None, 5, actor="system:demo", action="demo.purge", entity="demo:purge", refs={"demo_usage": 1})
    return client_for(app, Keys())


def _rows(client, query: str = "", user=ANA) -> list[dict]:
    response = client.get(f"/audit?{query}", headers=bearer(user))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_the_orgs_rows_newest_first_with_allow_listed_details(trail):
    made_up, approval, call = [r for r in _rows(trail) if not r["action"].startswith("org.")]
    assert made_up["action"] == "made.up" and made_up["details"] == {}
    assert approval["details"] == {
        "from_status": "pending",
        "to_status": "approved",
        "guardrail_flags": ["amount"],
    }
    assert call["details"] == {"valid": True, "input_tokens": 20}
    assert (call["actor"], call["entity"], call["model"]) == ("system:triage", "message:m1", "model-1")
    assert (call["tokens"], call["cost_usd"], call["latency_ms"]) == (30, 0.000012, 45)
    assert SECRET not in trail.get("/audit", headers=bearer()).text


def test_no_other_orgs_rows_and_no_system_rows(trail):
    assert {r["entity"] for r in _rows(trail)} >= {"message:m1", "draft:d1"}
    assert not {r["entity"] for r in _rows(trail)} & {"message:m2", "demo:purge", "org:globex"}
    assert _rows(trail, "entity=message:m2") == []
    assert _rows(trail, "action=demo.purge", BEN) == []
    assert [r["entity"] for r in _rows(trail, "action=llm.call", BEN)] == ["message:m2"]


def test_filters_and_cursor(trail):
    assert [r["action"] for r in _rows(trail, "entity=draft:d1")] == ["made.up", "draft.approve"]
    assert [r["entity"] for r in _rows(trail, "action=llm.call")] == ["message:m1"]
    seen, cursor = [], ""
    for _ in range(10):
        page = trail.get(f"/audit?limit=2&cursor={cursor}", headers=bearer()).json()
        seen += [r["id"] for r in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [r["id"] for r in _rows(trail)]
    for query in ("limit=101", "cursor=nonsense"):
        assert trail.get(f"/audit?{query}", headers=bearer()).status_code == 422, query
    assert trail.get("/audit").status_code == 401


@pytest.mark.parametrize(
    "key, value",
    [
        ("to_status", "maria@example.com"),
        ("to_status", "a sentence of free text"),
        ("to_status", None),
        ("version", "2"),
        ("guardrail_flags", ["amount", "Call 555-0134"]),
        ("contact_key", "a" * 64),
    ],
)
def test_a_value_of_another_shape_is_not_shown(key, value):
    assert details("draft.approve", {key: value}) == {}


REASONED = [f"send.{a}" for a in ("refused", "blocked", "queued", "deferred", "expired", "request_void")]


@pytest.mark.parametrize("action", REASONED)
def test_a_send_shows_its_reason_code_and_only_one_from_the_list(action):
    from app.domain.send_reasons import SEND_REASONS

    for code in SEND_REASONS:
        assert details(action, {"reason_code": code}) == {"reason_code": code}
    for other in ("made_up_code", "Call 555-0134", ["quiet_hours"], None, 1):
        assert details(action, {"reason_code": other}) == {}
    assert details(action, {"reason": "quiet_hours"}) == {}  # rows from before have only this


def test_no_other_action_shows_a_reason_code():
    from app.domain import audit_view

    shown = {a for a in audit_view._ALLOWED if details(a, {"reason_code": "quiet_hours"})}
    assert shown == set(REASONED)


def test_every_allow_listed_key_has_a_shape_and_none_is_free_text():
    from app.domain import audit_view

    for action, keys in audit_view._ALLOWED.items():
        assert set(keys.split()) <= set(audit_view._CHECKS), action
    banned = {"output", "reason", "reasons", "error", "contact_key", "provider_message_id"}
    assert not banned & set(audit_view._CHECKS)
