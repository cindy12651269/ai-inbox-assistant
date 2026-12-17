"""Hybrid search on real Postgres with pgvector: results, org isolation, model separation, triage."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import select

from app.cli import kb as cli
from app.cli.seed_demo import seed_knowledge_base
from app.config import Settings
from app.db.models import DraftRecord, KbChunk
from app.db.session import make_sessionmaker
from app.domain.kb import prepare_query
from app.flow.defaults import default_deps
from app.llm.embeddings import EmbeddingResponse, HashingEmbedder
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import SEED_EMAILS
from app.retrieval.postgres import KnowledgeBaseError, PgKnowledgeBase
from app.services import kb
from app.services.ingest import fetch_and_store
from app.services.triage import triage_new
from tests.factories import audit_rows
from tests.pg import URL, drop_everything, empty_database, needs_postgres
from tests.test_migrations import _config

pytestmark = needs_postgres


@pytest.fixture(autouse=True)
def _allow_local_db(monkeypatch):
    """The suite blocks all sockets; this module talks to the local test database on purpose."""
    monkeypatch.undo()


@pytest.fixture
def sessions():
    """The migrated database, so the full-text query runs against the real index."""
    engine = empty_database()
    command.upgrade(_config(URL), "head")
    yield make_sessionmaker(engine)
    drop_everything(engine)
    engine.dispose()


class Axis:
    """A tiny embedder: one dimension per topic word, so distances are obvious."""

    is_baseline = False
    min_similarity = 0.5

    def __init__(self, model="axis", topics=("refund", "booking", "quote"), padding=0):
        self.model, self.topics, self.padding = model, topics, padding
        self.calls = 0

    def embed(self, texts, *, kind):
        self.calls += 1
        # A small extra component, different for documents and queries: two texts with no topic
        # word are then unrelated, not identical.
        side = (0.01, 0.0) if kind == "document" else (0.0, 0.01)
        vectors = []
        for text in texts:
            hits = [float(t in text.lower()) for t in self.topics]
            vectors.append((*hits, *[0.0] * self.padding, *side))
        return EmbeddingResponse(tuple(vectors), None, None)


def add(sessions, embedder, org, source, text):
    with sessions() as s:
        kb.ingest(s, embedder, org_id=org, source=source, content=text.encode())


def search(sessions, embedder, org, query, k=3):
    return PgKnowledgeBase(sessions, embedder).search(org, query, k, on_call=lambda call: None)


def arms(sessions, embedder, org, query):
    """(vector texts, full-text texts) before fusion."""
    knowledge_base = PgKnowledgeBase(sessions, embedder)
    query = prepare_query(query)
    [vector] = embedder.embed([query], kind="query").vectors
    with sessions() as s:
        by_id = dict(s.execute(select(KbChunk.id, KbChunk.text)).all())
        return (
            [by_id[i] for i in knowledge_base.vector_search(s, org, vector)],
            [by_id[i] for i in knowledge_base.text_search(s, org, query)],
        )


def test_hybrid_search_joins_both_methods(sessions):
    embedder = Axis()
    add(sessions, embedder, "acme", "a.md", "Refund decisions are made by the service lead.")
    add(sessions, embedder, "acme", "b.md", "Technicians bring their own ladders.")
    add(sessions, embedder, "acme", "c.md", "Parking is behind the workshop.")
    # A whole email: most of its words are in no passage, so the terms must be OR-ed.
    email = "Hello, I would like a refund. Also, do your people carry ladders? Kind regards"
    vector, full_text = arms(sessions, embedder, "acme", email)
    assert vector == ["Refund decisions are made by the service lead."]
    assert len(full_text) == 2
    found = search(sessions, embedder, "acme", email)
    assert [p.source for p in found] == ["a.md", "b.md"]  # found by both first
    assert search(sessions, embedder, "acme", email, k=1)[0].source == "a.md"
    assert search(sessions, embedder, "acme", "zebra") == []


def test_an_org_without_a_knowledge_base_makes_no_model_call(sessions):
    embedder = Axis()
    add(sessions, embedder, "globex", "a.md", "refund")
    calls = embedder.calls
    assert search(sessions, embedder, "acme", "refund") == [] and embedder.calls == calls


def test_no_method_ever_crosses_orgs(sessions):
    embedder = Axis()
    for org, word in (("acme", "aardvark"), ("globex", "walrus")):
        add(sessions, embedder, org, "faq.md", f"Refund and booking rules, code {word}.")
    query = "refund booking rules aardvark walrus"
    for org, mine, theirs in (("acme", "aardvark", "walrus"), ("globex", "walrus", "aardvark")):
        vector, full_text = arms(sessions, embedder, org, query)
        texts = vector + full_text + [p.text for p in search(sessions, embedder, org, query, k=10)]
        assert len(texts) == 3 and all(mine in t and theirs not in t for t in texts)
    assert search(sessions, embedder, "initech", query) == []
    with sessions() as s:
        kb.delete_document(s, org_id="acme", source="faq.md")
    assert search(sessions, embedder, "acme", query) == []
    assert len(search(sessions, embedder, "globex", query)) == 1


@pytest.mark.parametrize("other_org", ["acme", "globex"])
def test_models_of_different_sizes_are_never_compared_or_returned_together(sessions, other_org):
    small, large = Axis("small"), Axis("large", padding=20)
    add(sessions, small, "acme", "small.md", "Refund rules, small.")
    add(sessions, large, other_org, "large.md", "Refund rules, large.")
    for embedder, org, name in ((small, "acme", "small"), (large, other_org, "large")):
        vector, full_text = arms(sessions, embedder, org, "refund rules")
        assert vector == full_text == [f"Refund rules, {name}."]
        assert [p.source for p in search(sessions, embedder, org, "refund rules")] == [f"{name}.md"]


def test_a_knowledge_base_of_another_model_is_an_error_not_an_empty_answer(sessions):
    add(sessions, Axis("old"), "acme", "a.md", "refund")
    new = Axis("new")
    with pytest.raises(KnowledgeBaseError, match="ingest"):
        search(sessions, new, "acme", "refund")
    assert new.calls == 0
    with pytest.raises(KnowledgeBaseError, match="ingest"):
        PgKnowledgeBase(sessions, new).check_ready("acme")  # no model call, no triage needed
    PgKnowledgeBase(sessions, Axis("old")).check_ready("acme")
    PgKnowledgeBase(sessions, new).check_ready("other-org-without-a-knowledge-base")


def test_the_demo_inbox_drafts_cite_only_the_org_s_own_knowledge_base(sessions):
    """End to end with the offline baselines: seed, triage, cite, audit."""
    since = datetime(1970, 1, 1, tzinfo=UTC)
    with sessions() as s:
        fetch_and_store(s, FakeMailProvider(), org_id="demo", since=since)
        seed_knowledge_base(s, HashingEmbedder(), "demo")
    add(sessions, HashingEmbedder(), "globex", "secret.md", "Damaged order invoice quote appointment walrus.")
    with sessions() as s:
        results = triage_new(s, default_deps(Settings.from_env({}), sessions=sessions), org_id="demo")
        assert len(results) == len(SEED_EMAILS) and {r.outcome for r in results} == {"drafted"}
        drafts = s.scalars(select(DraftRecord)).all()
        assert sum(bool(d.citations) for d in drafts) >= 10
        cited = [c for d in drafts for c in d.citations]
        assert not any(c["id"] in d.body for d in drafts for c in d.citations)
        assert cited and not any("walrus" in c["text"] or c["source"] == "secret.md" for c in cited)
        mine = {str(i) for i in s.scalars(select(KbChunk.id).where(KbChunk.org_id == "demo"))}
        assert {i for d in drafts for i in d.retrieved_passage_ids} <= mine
        queries = [r for r in audit_rows(s, "embedding.call") if r.payload["purpose"] == "query"]
        assert len(queries) == len(SEED_EMAILS)
        assert all("text" not in r.payload and r.payload["inputs"] == 1 for r in queries)


def test_the_search_command_prints_passages_and_audits_its_model_call(sessions, monkeypatch, capsys):
    for name in ("EMBEDDING_PROVIDER", "OLLAMA_EMBEDDING_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", URL)
    add(sessions, HashingEmbedder(), "acme", "faq.md", "Damaged orders need a photo.")
    cli.main(["--org", "acme", "search", "damaged order photo"])
    assert "passages=1" in capsys.readouterr().out
    with sessions() as s:
        [row] = [r for r in audit_rows(s, "embedding.call") if r.payload["purpose"] == "query"]
        assert row.payload == {"org_id": "acme", "purpose": "query", "inputs": 1, "valid": True}
        assert row.entity == "org:acme"
