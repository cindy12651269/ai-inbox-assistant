"""POST /orgs (task 2.3, ADR 0027). On Postgres the app connects as inbox_app and the org is made
by `create_own_org`."""

from __future__ import annotations

import json
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db.models import AuditLog, Member, Org
from app.db.org import bind_org
from app.main import create_app
from app.services import orgs
from tests.factories import ORG, add_draft
from tests.signin import ANA, NOBODY, OTHER_KEY, Keys, add_test_members, bearer, client_for


@pytest.fixture
def world(app_db):
    """Ana in acme and Ben in globex; NOBODY is signed up and belongs to no org."""
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    return client_for(factory, Keys()), owner


def _create(client, name="Riverside Cleaning", user=NOBODY, **extra):
    return client.post("/orgs", json={"name": name, **extra}, headers=bearer(user))


def _all(owner, model):
    """Every org's rows: the owner in these tests is not held by row level security."""
    with owner() as s:
        return list(s.scalars(select(model)))


def test_a_new_user_gets_an_org_as_its_owner(world):
    client, owner = world
    assert client.get("/me", headers=bearer(NOBODY)).status_code == 403
    response = _create(client, "  Riverside Cleaning  ")
    assert response.status_code == 201, response.text
    org = response.json()["org"]
    assert (org["name"], response.json()["role"]) == ("Riverside Cleaning", "owner")
    me = client.get("/me", headers=bearer(NOBODY)).json()
    assert (me["org"], me["role"]) == (org, "owner")
    [row] = [r for r in _all(owner, AuditLog) if r.action == "org.create"]
    assert (row.org_id, row.actor) == (org["id"], f"reviewer:{NOBODY}")
    assert row.payload == {"org_id": org["id"], "user_id": str(NOBODY)}  # no name, no email


@pytest.mark.parametrize("user", [ANA, NOBODY])
def test_a_member_gets_no_second_org(world, user):
    client, owner = world
    if user == NOBODY:
        assert _create(client).status_code == 201
    before = len(_all(owner, Org)), len(_all(owner, Member))
    assert _create(client, "Another", user).status_code == 409
    assert (len(_all(owner, Org)), len(_all(owner, Member))) == before


def test_two_requests_at_once_make_one_org(world, monkeypatch):
    client, owner = world
    if owner.kw["bind"].dialect.name != "postgresql":
        pytest.skip("Postgres only: SQLite here has one connection")
    both = threading.Barrier(2, timeout=10)
    real, seen = orgs.membership, threading.local()

    def membership(session, user_id):
        found = real(session, user_id)
        if not getattr(seen, "waited", False):  # both have looked before either writes
            seen.waited = True
            both.wait()
        return found

    monkeypatch.setattr(orgs, "membership", membership)
    statuses = []
    threads = [threading.Thread(target=lambda: statuses.append(_create(client).status_code)) for _ in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(statuses) == [201, 409]
    assert len(_all(owner, Org)) == 3 and len(_all(owner, Member)) == 3


@pytest.mark.parametrize(
    "name", ["", "   ", "x" * 201, "x" * 1001, "a\x00b", "a\nb", "\u200b\u200b", "\ud800", None, 7]
)
def test_a_name_that_cannot_be_used_is_a_422(world, name):
    client, owner = world
    body = TestClient(client.app, raise_server_exceptions=False)
    body.headers["Content-Type"] = "application/json"
    response = body.post("/orgs", content=json.dumps({"name": name}), headers=bearer(NOBODY))
    assert response.status_code == 422, response.text
    assert len(_all(owner, Org)) == 2


@pytest.mark.parametrize(
    "headers", [{}, bearer(NOBODY, aud="anon"), bearer(NOBODY, exp=1), bearer(NOBODY, key=OTHER_KEY)]
)
def test_a_missing_or_invalid_token_makes_nothing(world, headers):
    client, owner = world
    assert client.post("/orgs", json={"name": "x"}, headers=headers).status_code == 401
    assert len(_all(owner, Org)) == 2


def test_the_body_cannot_name_a_user_or_an_org(world):
    client, owner = world
    response = _create(client, user_id=str(ANA), org_id=ORG, role="reviewer")
    assert response.status_code == 201
    assert response.json()["org"]["id"] != ORG and response.json()["role"] == "owner"
    assert {m.user_id: m.org_id for m in _all(owner, Member)}[NOBODY] == response.json()["org"]["id"]


def test_a_failed_audit_write_leaves_no_org(world, monkeypatch):
    client, owner = world

    def fail(*args, **kwargs):
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    with monkeypatch.context() as patch:
        patch.setattr(orgs, "record", fail)
        assert _create(TestClient(client.app, raise_server_exceptions=False)).status_code == 500
    assert len(_all(owner, Org)) == 2 and len(_all(owner, Member)) == 2
    assert _create(client).status_code == 201


def test_a_new_owner_sees_nothing_of_another_org(world):
    client, owner = world
    with owner() as s:
        bind_org(s, ORG)
        add_draft(s, org_id=ORG)
        s.commit()
    assert client.get("/drafts", headers=bearer(ANA)).json()["items"]
    org = _create(client).json()["org"]
    for path in ("/messages", "/drafts", "/memories", "/tasks", "/extractions", "/kb/documents"):
        response = client.get(path, headers=bearer(NOBODY))
        assert response.status_code == 200, path
        found = response.json()
        assert (found["items"] if isinstance(found, dict) else found) == [], path
    entries = client.get("/audit", headers=bearer(NOBODY)).json()["items"]
    assert [e["action"] for e in entries] == ["org.create"]
    assert client.get("/me", headers=bearer(NOBODY)).json()["org"] == org


def test_orgs_is_not_mounted_in_the_demo():
    env = {"DEMO_MODE": "true", "DEMO_SECRET": "x" * 32}
    assert "/orgs" not in create_app(Settings.from_env(env)).openapi()["paths"]
    demo = TestClient(create_app(Settings.from_env(env)))
    assert demo.post("/orgs", json={"name": "x"}).status_code == 404
