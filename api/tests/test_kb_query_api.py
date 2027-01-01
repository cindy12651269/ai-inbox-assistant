"""POST /kb/query (task 2.17): the drafts' own search, for a signed-in reviewer. The rules run on a
stand-in search; the last test on Postgres, as `inbox_app` under row level security."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api import deps
from app.api.kb import MAX_PASSAGES, MAX_QUESTION
from app.db.models import AuditLog
from app.db.org import bind_org
from app.retrieval.base import ModelCall, Passage
from app.retrieval.postgres import KnowledgeBaseError, PgKnowledgeBase
from app.services import kb, orgs
from tests.pg import needs_postgres
from tests.signin import ANA, BEN, NOBODY, Keys, bearer, client_for
from tests.test_kb import FixedEmbedder

QUESTION = "When are you open? Ask jo@example.com"


class Search:
    """Finds `limit` long passages; `fail` is raised after the model call, `broken` instead of it."""

    def __init__(self, fail: Exception | None = None, broken: Exception | None = None):
        self.fail, self.broken, self.asked = fail, broken, []

    def search(self, org_id, query, k, *, on_call):
        self.asked.append((org_id, query, k))
        if self.broken:
            raise self.broken
        on_call(ModelCall("embed-1", 12, 7, None, type(self.fail).__name__ if self.fail else None))
        if self.fail:
            raise self.fail
        return [Passage(f"p{i}", "faq.md", "x" * 9000) for i in range(k)]


def world(app_db, search):
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="Acme", user_id=ANA, role="owner")
        orgs.add_member(s, org_id="acme", name="Acme", user_id=NOBODY, role="reviewer")
        orgs.add_member(s, org_id="globex", name="Globex", user_id=BEN, role="owner")
    client = client_for(app, Keys())
    client.app.dependency_overrides[deps.get_knowledge_base] = lambda: search
    return client, owner


def ask(client, user=ANA, **body):
    return client.post("/kb/query", json={"query": QUESTION, **body}, headers=bearer(user))


def calls(owner, org="acme") -> list[AuditLog]:
    with owner() as s:
        bind_org(s, org)
        query = select(AuditLog).where(AuditLog.org_id == org, AuditLog.action == "embedding.call")
        return list(s.scalars(query))


def test_owner_and_reviewer_get_limited_passages_and_each_call_is_audited(app_db):
    search = Search()
    client, owner = world(app_db, search)
    for user in (ANA, NOBODY):
        response = ask(client, user)
        assert response.status_code == 200
        passages = response.json()["passages"]
        assert [(p["id"], p["source"], len(p["text"])) for p in passages] == [
            (f"p{i}", "faq.md", 2000) for i in range(3)
        ]
    assert search.asked == [("acme", QUESTION, 3)] * 2
    found = calls(owner)
    assert {r.actor for r in found} == {f"reviewer:{ANA}", f"reviewer:{NOBODY}"}
    assert (found[0].model, found[0].tokens, found[0].latency_ms) == ("embed-1", 7, 12)
    assert found[0].entity == "org:acme"
    assert found[0].payload == {"org_id": "acme", "purpose": "query", "inputs": 1, "valid": True}


def test_a_failed_model_call_is_audited_and_says_nothing_of_the_error(app_db):
    client, owner = world(app_db, Search(fail=TimeoutError("http://ollama/secret")))
    response = ask(client)
    assert (response.status_code, response.json()) == (502, {"detail": "the question could not be embedded"})
    assert [(r.payload["valid"], r.payload["error"]) for r in calls(owner)] == [(False, "TimeoutError")]


def test_another_embedding_model_is_a_conflict_without_a_call(app_db):
    client, owner = world(app_db, Search(broken=KnowledgeBaseError("ingest its files again")))
    assert ask(client).status_code == 409
    assert calls(owner) == []


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "  "},
        {"query": "x" * (MAX_QUESTION + 1)},
        {"limit": 0},
        {"limit": MAX_PASSAGES + 1},
        {"org_id": "globex"},
    ],
)
def test_bad_input_is_refused_before_the_search(app_db, body):
    search = Search()
    client, _ = world(app_db, search)
    assert ask(client, **body).status_code == 422
    assert search.asked == []


def test_the_token_is_checked_before_the_body(app_db):
    client, _ = world(app_db, Search())
    assert client.post("/kb/query", content=b"{").status_code == 401
    assert client.get("/kb/query", headers=bearer()).status_code == 405


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_only_the_callers_knowledge_base_is_searched(app_db):
    embedder = FixedEmbedder()
    client, owner = world(app_db, PgKnowledgeBase(app_db[0], embedder))
    with owner() as s:
        for org, text in (("acme", b"Acme opens at nine."), ("globex", b"Globex opens at noon.")):
            bind_org(s, org)
            kb.ingest(s, embedder, org_id=org, source="faq.md", content=text)
    for user, org, text in ((ANA, "acme", "Acme opens at nine."), (BEN, "globex", "Globex opens at noon.")):
        response = ask(client, user, query="When does it open?", limit=5)
        assert [p["text"] for p in response.json()["passages"]] == [text]
        assert len([r for r in calls(owner, org) if r.payload.get("purpose") == "query"]) == 1
