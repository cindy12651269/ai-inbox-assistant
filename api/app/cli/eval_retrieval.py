"""The retrieval and citation suites of `app.cli.eval` (task 1.10). Real Postgres with pgvector.

Retrieval compares the product's own `text_search`, `vector_search` and `fuse` on the eval knowledge
base. The minimum vector similarity is chosen on the dev cases only (ADR 0016).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.audit import record
from app.db.models import KbChunk, KbDocument
from app.db.org import bind_org
from app.domain.eval_cases import KbPassage, RetrievalCase, parse_jsonl
from app.domain.eval_report import THRESHOLDS, choose_threshold, mode_key
from app.domain.eval_run import Result, is_finished
from app.domain.kb import fuse, prepare_query
from app.flow import prompts
from app.flow.graph import build_graph
from app.flow.state import AuditBuffer, MessageView
from app.llm.embeddings import Embedder
from app.retrieval.postgres import PgKnowledgeBase
from app.services.kb import delete_document, ingest

TOP_K = 3  # what the draft gets


def load(evals: Path, name: str) -> tuple[RetrievalCase, ...]:
    return parse_jsonl(RetrievalCase, (evals / f"{name}.jsonl").read_text())


def org_for(embedder: Embedder) -> str:
    """One knowledge base per embedding model."""
    return "eval-kb-baseline" if embedder.is_baseline else "eval-kb-model"


def prepare_knowledge_base(
    sessions: sessionmaker[Session], embedder: Embedder, passages: Sequence[KbPassage]
) -> None:
    """Make the eval org hold exactly these passages, one document each."""
    org = org_for(embedder)
    wanted = {f"{p.id}.md": p.text for p in passages}
    with sessions() as session:
        bind_org(session, org)
        stored = session.scalars(select(KbDocument.source).where(KbDocument.org_id == org)).all()
        session.rollback()
        for source in set(stored) - set(wanted):
            delete_document(session, org_id=org, source=source)
        for source, text in wanted.items():
            ingest(session, embedder, org_id=org, source=source, content=text.encode())


def _ids(session: Session, org: str, chunks: Sequence[uuid.UUID]) -> list[str]:
    """Passage ids (file names without `.md`) of chunk ids, in the same order."""
    query = (
        select(KbChunk.id, KbDocument.source)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbChunk.org_id == org, KbChunk.id.in_(chunks))
    )
    names = {row.id: row.source.removesuffix(".md") for row in session.execute(query)}
    return [names[c] for c in chunks]


def search_case(
    sessions: sessionmaker[Session],
    embedder: Embedder,
    case: RetrievalCase,
    thresholds: Sequence[float],
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """The top passages of each mode and threshold, and each mode's latency in ms."""
    org = org_for(embedder)
    kb = PgKnowledgeBase(sessions, embedder)
    query = prepare_query(f"{case.subject}\n{case.body}")
    started = time.monotonic()
    vector = embedder.embed([query], kind="query")
    embed_ms = (time.monotonic() - started) * 1000
    found: dict[str, list[str]] = {}
    default = embedder.min_similarity
    with sessions() as session:
        bind_org(session, org)
        record(
            session,
            actor="system:eval",
            action="embedding.call",
            entity=f"eval:retrieval/{case.id}",
            model=embedder.model,
            tokens=vector.tokens,
            cost_usd=vector.cost_usd,
            latency_ms=int(embed_ms),
            refs={"org_id": org, "purpose": "query", "inputs": 1, "valid": True},
        )
        started = time.monotonic()
        by_text = kb.text_search(session, org, query)
        text_ms = (time.monotonic() - started) * 1000
        found["full-text"] = _ids(session, org, by_text[:TOP_K])
        try:
            for threshold in thresholds:
                embedder.min_similarity = threshold
                started = time.monotonic()
                by_vector = kb.vector_search(session, org, vector.vectors[0])
                vector_ms = (time.monotonic() - started) * 1000
                found[mode_key("vector", threshold)] = _ids(session, org, by_vector[:TOP_K])
                found[mode_key("hybrid", threshold)] = _ids(session, org, fuse(by_vector, by_text)[:TOP_K])
        finally:
            embedder.min_similarity = default
        session.commit()
    latency = {"full-text": text_ms, "vector": embed_ms + vector_ms}
    latency["hybrid"] = embed_ms + vector_ms + text_ms
    return found, {mode: round(ms) for mode, ms in latency.items()}


def run_retrieval(runner, embedder: Embedder, evals: Path) -> None:
    """Local and free, so every case runs again. The dev cases first: they choose the threshold."""
    sessions, store = runner.sessions, runner.store
    prepare_knowledge_base(sessions, embedder, parse_jsonl(KbPassage, (evals / "kb.jsonl").read_text()))
    default = embedder.min_similarity
    dev, reported = load(evals, "retrieval_dev"), load(evals, "retrieval")
    # Loads a local model before anything is timed; audited like every search, and not kept.
    search_case(sessions, embedder, dev[0], [default])

    def run(suite: str, case: RetrievalCase, thresholds: Sequence[float]) -> dict[str, list[str]]:
        found, latency = search_case(sessions, embedder, case, thresholds)
        store.save(
            suite,
            Result(
                backend=embedder.model,
                case_id=case.id,
                fingerprint=runner.mark(case.subject, case.body),
                at=datetime.now(UTC),
                commit=runner.commit,
                output={"found": found, "latency_ms": latency, "default_threshold": default},
            ),
        )
        return found

    chosen = choose_threshold(dev, {c.id: run("retrieval_dev", c, THRESHOLDS) for c in dev})
    for case in reported:
        run("retrieval", case, sorted({default, chosen}))


def run_citation(runner, embedder: Embedder, evals: Path, *, threshold: float) -> None:
    """The whole flow on each reported case, with hybrid retrieval: what does the draft cite?"""
    # Imported here: `app.cli.eval` imports this module.
    from app.cli.eval import SENDER, stop_reason

    kb_text = (evals / "kb.jsonl").read_text()
    prepare_knowledge_base(runner.sessions, embedder, parse_jsonl(KbPassage, kb_text))
    embedder.min_similarity = threshold
    org = org_for(embedder)
    deps = runner.deps(kb=PgKnowledgeBase(runner.sessions, embedder))
    done = runner.store.results("citation")
    pending = []
    for case in load(evals, "retrieval"):
        view = MessageView(uuid.uuid4(), org, SENDER, case.subject, case.body)
        mark = runner.mark(
            prompts.CLASSIFY_SYSTEM,
            prompts.URGENCY_SYSTEM,
            prompts.DRAFT_SYSTEM,
            prompts.email_section(view),
            embedder.model,
            threshold,
            kb_text,
        )
        if not is_finished(done, runner.llm.model, case.id, mark):
            pending.append((case, view, mark))
    runner.left = len(pending)
    for case, view, mark in pending:
        runner.before_case(3)
        audit = AuditBuffer()
        try:
            state = build_graph(deps, audit).invoke({"message": view})
        except Exception as exc:
            runner.finish_calls(audit)
            raise stop_reason(case.id, exc) from exc
        output = None
        if "draft" in state:
            sources = {p.id: p.source.removesuffix(".md") for p in state["passages"]}
            output = {
                "embedder": embedder.model,
                "retrieved": list(sources.values()),
                # An id the draft was not given counts as a citation of nothing real.
                "cited": [sources.get(i, "(unknown)") for i in state["draft"].cited_passage_ids],
            }
        runner.store.save(
            "citation",
            Result(
                backend=runner.llm.model,
                case_id=case.id,
                fingerprint=mark,
                at=datetime.now(UTC),
                commit=runner.commit,
                output=output,
                calls=runner.finish_calls(audit),
                error=state.get("failure"),
            ),
        )
        runner.left -= 1
