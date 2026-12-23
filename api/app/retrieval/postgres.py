"""Hybrid search over an org's knowledge base: pgvector plus Postgres full-text (ADR 0014).

Postgres only. Every statement filters by `org_id`, and by `embedding_model`: vectors of different
models are not comparable, and passages of different models are never returned together.
"""

from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import KbChunk
from app.db.org import bind_org
from app.domain.kb import fuse, prepare_query, search_terms
from app.llm.embeddings import Embedder
from app.retrieval.base import ModelCall, OnModelCall, Passage

CANDIDATES = 20  # per method, before fusion


class KnowledgeBaseError(RuntimeError):
    """The knowledge base cannot be searched as configured."""


# Ties are broken by (source, position), never by the random chunk id: a tie must rank the same
# on every run (#104).
# MATERIALIZED: the rows are filtered before any distance is computed. Postgres may otherwise
# evaluate the distance first, and fail on a vector of another model's size.
_VECTOR = text("""
WITH mine AS MATERIALIZED (
    SELECT c.id, c.embedding, d.source, c.position FROM kb_chunks c
    JOIN kb_documents d ON d.id = c.document_id AND d.org_id = c.org_id
    WHERE c.org_id = :org AND c.embedding_model = :model
), scored AS (
    SELECT id, source, position, embedding <=> CAST(:vector AS vector) AS distance FROM mine
)
SELECT id FROM scored WHERE distance <= :max_distance ORDER BY distance, source, position LIMIT :n
""")

# The expression must match the GIN index of migration 0006.
_FULL_TEXT = text("""
SELECT c.id FROM kb_chunks c
JOIN kb_documents d ON d.id = c.document_id AND d.org_id = c.org_id
WHERE c.org_id = :org AND c.embedding_model = :model
  AND to_tsvector('english', c.text) @@ to_tsquery('english', :terms)
ORDER BY ts_rank_cd(to_tsvector('english', c.text), to_tsquery('english', :terms)) DESC,
         d.source, c.position
LIMIT :n
""")

_PASSAGES = text("""
SELECT c.id, c.text, d.source FROM kb_chunks c
JOIN kb_documents d ON d.id = c.document_id AND d.org_id = c.org_id
WHERE c.org_id = :org AND c.embedding_model = :model AND c.id = ANY(:ids)
""")


class PgKnowledgeBase:
    def __init__(self, sessions: sessionmaker[Session], embedder: Embedder) -> None:
        self._sessions = sessions
        self._embedder = embedder

    def search(self, org_id: str, query: str, k: int, *, on_call: OnModelCall) -> list[Passage]:
        """The k best passages: vector and full-text rankings merged by reciprocal rank fusion.
        An org with no knowledge base gets none, without a model call."""
        query = prepare_query(query)
        if not query.strip() or not self._has_chunks(org_id):
            return []
        vector = self._embed(query, on_call)  # no transaction is open during the call
        with self._sessions() as session:
            bind_org(session, org_id)
            ids = fuse(self.vector_search(session, org_id, vector), self.text_search(session, org_id, query))
            return self._passages(session, org_id, ids[:k])

    def vector_search(self, session: Session, org_id: str, vector: tuple[float, ...]) -> list[uuid.UUID]:
        params = {
            "org": org_id,
            "model": self._embedder.model,
            "vector": json.dumps(vector),
            "max_distance": 1 - self._embedder.min_similarity,
            "n": CANDIDATES,
        }
        return list(session.scalars(_VECTOR, params))

    def text_search(self, session: Session, org_id: str, query: str) -> list[uuid.UUID]:
        """Any of the query's words may match: ANDing a whole email would match nothing."""
        terms = search_terms(query)
        if not terms:
            return []
        params = {"org": org_id, "model": self._embedder.model, "terms": " | ".join(terms), "n": CANDIDATES}
        return list(session.scalars(_FULL_TEXT, params))

    def check_ready(self, org_id: str) -> None:
        """Raise KnowledgeBaseError now if the org's knowledge base was embedded with another model,
        so that a run can stop before its first LLM call instead of failing at retrieval."""
        self._has_chunks(org_id)

    def _has_chunks(self, org_id: str) -> bool:
        """False for an empty knowledge base. Chunks of other models only are an error: answering
        with nothing would look like an empty knowledge base."""
        with self._sessions() as session:
            bind_org(session, org_id)
            mine = select(KbChunk.id).where(KbChunk.org_id == org_id).limit(1)
            if session.scalar(mine) is None:
                return False
            if session.scalar(mine.where(KbChunk.embedding_model == self._embedder.model)) is None:
                raise KnowledgeBaseError(
                    "the knowledge base was embedded with another model; ingest its files again"
                )
            return True

    def _embed(self, query: str, on_call: OnModelCall) -> tuple[float, ...]:
        started = time.monotonic()

        def latency() -> int:
            return int((time.monotonic() - started) * 1000)

        try:
            response = self._embedder.embed([query], kind="query")
        except Exception as exc:
            on_call(ModelCall(self._embedder.model, latency(), error=type(exc).__name__))
            raise
        on_call(ModelCall(self._embedder.model, latency(), response.tokens, response.cost_usd))
        return response.vectors[0]

    def _passages(self, session: Session, org_id: str, ids: list[uuid.UUID]) -> list[Passage]:
        if not ids:
            return []
        params = {"org": org_id, "model": self._embedder.model, "ids": ids}
        rows = {row.id: row for row in session.execute(_PASSAGES, params)}
        return [Passage(str(i), rows[i].source, rows[i].text) for i in ids if i in rows]
