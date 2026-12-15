"""The retrieval and citation suites end to end, with the offline baselines, on real Postgres."""

from __future__ import annotations

import shutil

import pytest
from alembic import command

from app.cli import eval as eval_cli
from app.cli import eval_retrieval
from app.config import Settings
from app.db.models import AuditLog
from app.db.session import make_sessionmaker
from app.domain import eval_gates
from app.llm.embeddings import HashingEmbedder
from app.llm.keyword import KeywordLLM
from tests.pg import URL, drop_everything, empty_database, needs_postgres
from tests.test_migrations import _config

pytestmark = needs_postgres


@pytest.fixture(autouse=True)
def _allow_local_db(monkeypatch):
    """The suite blocks all sockets; this module talks to the local test database on purpose."""
    monkeypatch.undo()


@pytest.fixture
def sessions():
    engine = empty_database()
    command.upgrade(_config(URL), "head")
    yield make_sessionmaker(engine)
    drop_everything(engine)
    engine.dispose()


def test_retrieval_then_citation_then_report(sessions, tmp_path):
    for name in ("kb", "classification", "retrieval", "retrieval_dev"):
        shutil.copy(eval_cli.EVALS_DIR / f"{name}.jsonl", tmp_path)
    store = eval_cli.Store(tmp_path / "results")
    runner = eval_cli.Runner(KeywordLLM(), Settings.from_env({}), store, sessions)
    embedder = HashingEmbedder()

    eval_retrieval.run_retrieval(runner, embedder, tmp_path)
    threshold = eval_cli.tuned_threshold(store, tmp_path, embedder)
    eval_retrieval.run_citation(runner, embedder, tmp_path, threshold=threshold)

    assert len(store.results("retrieval")) == 20 and len(store.results("retrieval_dev")) == 12
    assert len(store.results("citation")) == 20
    assert embedder.min_similarity == threshold
    text = eval_cli.write_report(tmp_path, store)
    assert "hybrid, tuned" in text and "Cites a gold passage" in text
    with sessions() as session:
        assert session.query(AuditLog).filter_by(action="embedding.call").count() > 32


def test_hashing_retrieval_still_meets_its_gates(sessions, tmp_path):
    """The hashing baseline run again on the committed cases, against the gates of task 2.22."""
    for name in ("kb", "classification", "retrieval", "retrieval_dev"):
        shutil.copy(eval_cli.EVALS_DIR / f"{name}.jsonl", tmp_path)
    store = eval_cli.Store(tmp_path / "results")
    runner = eval_cli.Runner(KeywordLLM(), Settings.from_env({}), store, sessions)
    eval_retrieval.run_retrieval(runner, HashingEmbedder(), tmp_path)

    reported = eval_retrieval.load(tmp_path, "retrieval")
    scores = eval_gates.retrieval_scores(reported, store.results("retrieval"))
    gates = eval_gates.Gates.model_validate_json((eval_cli.EVALS_DIR / "gates.json").read_text())
    mine = {k: v for k, v in gates.min.items() if k.startswith("retrieval/hashing-baseline-v1/")}
    assert mine and eval_gates.check(eval_gates.Gates(min=mine), scores) == []
