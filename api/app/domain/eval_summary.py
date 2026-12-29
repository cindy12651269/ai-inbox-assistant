"""The main numbers of the saved eval results, for the usage page (task 2.4, ADR 0028). Pure.

They describe the synthetic test set, never an org's own mail.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from app.domain import eval_gates
from app.domain.eval_cases import ClassificationCase, RetrievalCase
from app.domain.eval_report import mode_key
from app.domain.eval_run import Result
from app.domain.ocr_eval import ITEMS


class EvalNumber(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    suite: str  # "classification", "retrieval", "citation" or "documents"
    measure: str
    model: str
    run_date: str  # "YYYY-MM-DD", UTC, of the last case run
    correct: int
    total: int


def summarize(
    classification_cases: Sequence[ClassificationCase],
    retrieval_cases: Sequence[RetrievalCase],
    results: dict[str, Sequence[Result]],
) -> list[EvalNumber]:
    """`results` by suite. Totals are the cases that can be right: for retrieval and citation,
    those with a passage that answers them."""
    out: list[EvalNumber] = []

    def add(suite: str, backend: str, measure: str, correct: float, total: int) -> None:
        latest = max(r.at for r in results[suite] if r.backend == backend)
        out.append(
            EvalNumber(
                suite=suite,
                measure=measure,
                model=backend,
                run_date=latest.date().isoformat(),
                correct=int(correct),
                total=total,
            )
        )

    def backends(suite: str) -> list[str]:
        return sorted({r.backend for r in results[suite]})

    scores = eval_gates.classification_scores(classification_cases, results["classification"])
    for backend in backends("classification"):
        prefix = f"classification/{backend}"
        cases = int(scores[f"{prefix}/cases"])
        add("classification", backend, "Email category right", scores[f"{prefix}/category"], cases)
        add("classification", backend, "Urgency right", scores[f"{prefix}/urgency"], cases)
    scores = eval_gates.retrieval_scores(retrieval_cases, results["retrieval"])
    for backend in backends("retrieval"):
        thresholds = {r.output["default_threshold"] for r in results["retrieval"] if r.backend == backend}
        mode = mode_key("hybrid", thresholds.pop())  # what the app searches with
        prefix = f"retrieval/{backend}"
        measure = "Right passage in the top 3 (hybrid search)"
        add("retrieval", backend, measure, scores[f"{prefix}/{mode}/hit@3"], int(scores[f"{prefix}/cases"]))
    scores = eval_gates.citation_scores(retrieval_cases, results["citation"])
    answerable = {c.id for c in retrieval_cases if c.gold}
    for backend in backends("citation"):
        cases = sum(r.backend == backend and r.case_id in answerable for r in results["citation"])
        add(
            "citation",
            backend,
            "Draft cites a right passage",
            scores[f"citation/{backend}/cites_gold"],
            cases,
        )
    scores = eval_gates.document_scores(results["documents"])
    for backend in backends("documents"):
        prefix = f"documents/{backend}"
        items = int(scores[f"{prefix}/cases"]) * len(ITEMS)
        add("documents", backend, "Document fields and type right", scores[f"{prefix}/items_right"], items)
    return out
