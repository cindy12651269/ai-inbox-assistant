"""Regression gates on the saved eval results (task 2.22, ADR 0017). Pure: no model, no network.

`scores` turns the files in `evals/results/` into flat counts; `check` compares them with the
floors and ceilings in `evals/gates.json`. A gated score that is missing fails, so deleting a
result cannot pass the gate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from app.domain.eval_cases import ClassificationCase, RetrievalCase
from app.domain.eval_run import Result
from app.domain.ocr_eval import ITEMS


class Gates(BaseModel):
    """`min`: the score must be at least this. `max`: at most. Keys are those of `scores`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min: dict[str, float] = {}
    max: dict[str, float] = {}


def classification_scores(cases: Sequence[ClassificationCase], results: Sequence[Result]) -> dict[str, float]:
    by_id = {c.id: c for c in cases}
    out: dict[str, float] = {}
    for backend in sorted({r.backend for r in results}):
        mine = [r for r in results if r.backend == backend and r.case_id in by_id]
        got = lambda r, key: (r.output or {}).get(key)  # noqa: E731
        right = [r for r in mine if got(r, "category") == by_id[r.case_id].category.value]
        prefix = f"classification/{backend}"
        out[f"{prefix}/cases"] = len(mine)
        out[f"{prefix}/category"] = len(right)
        out[f"{prefix}/urgency"] = sum(got(r, "urgency") == by_id[r.case_id].urgency.value for r in mine)
        for category in sorted({c.category.value for c in cases}):
            out[f"{prefix}/category:{category}"] = sum(
                by_id[r.case_id].category.value == category for r in right
            )
    return out


def retrieval_scores(cases: Sequence[RetrievalCase], results: Sequence[Result]) -> dict[str, float]:
    """Per backend and search mode: answerable cases with a gold passage in the top 3, those with it
    first, and the mean reciprocal rank. Modes are the keys of the saved `found`."""
    by_id = {c.id: c for c in cases if c.gold}
    out: dict[str, float] = {}
    for backend in sorted({r.backend for r in results}):
        mine = [r for r in results if r.backend == backend and r.case_id in by_id and r.output]
        out[f"retrieval/{backend}/cases"] = len(mine)
        for mode in sorted({m for r in mine for m in r.output["found"]}):
            ranks = []
            for r in mine:
                found = r.output["found"].get(mode, [])
                ranks.append(next((i for i, p in enumerate(found, 1) if p in by_id[r.case_id].gold), 0))
            out[f"retrieval/{backend}/{mode}/hit@3"] = sum(rank > 0 for rank in ranks)
            out[f"retrieval/{backend}/{mode}/hit@1"] = sum(rank == 1 for rank in ranks)
            out[f"retrieval/{backend}/{mode}/mrr"] = round(sum(1 / r for r in ranks if r) / len(ranks), 4)
    return out


def citation_scores(cases: Sequence[RetrievalCase], results: Sequence[Result]) -> dict[str, float]:
    by_id = {c.id: c for c in cases}
    out: dict[str, float] = {}
    for backend in sorted({r.backend for r in results}):
        mine = [r for r in results if r.backend == backend and r.case_id in by_id]
        cited = {r.case_id: set((r.output or {}).get("cited", [])) for r in mine}
        out[f"citation/{backend}/cases"] = len(mine)
        out[f"citation/{backend}/cites_gold"] = sum(
            bool(cited[r.case_id] & set(by_id[r.case_id].gold)) for r in mine
        )
    return out


def document_scores(results: Sequence[Result]) -> dict[str, float]:
    out: dict[str, float] = {}
    for backend in sorted({r.backend for r in results}):
        mine = [r for r in results if r.backend == backend and r.output]
        prefix = f"documents/{backend}"
        out[f"{prefix}/cases"] = len(mine)
        out[f"{prefix}/items_right"] = sum(len(ITEMS) - len(r.output["wrong"]) for r in mine)
        out[f"{prefix}/wrong_skipped_review"] = sum(
            len(r.output["wrong"]) for r in mine if r.output["validated"]
        )
        out[f"{prefix}/failed"] = sum(bool(r.output["failed"]) for r in mine)
    return out


def check(gates: Gates, scores: Mapping[str, float]) -> list[str]:
    """What is wrong, one line each; empty when every gate holds."""
    problems = []
    for key, floor in sorted(gates.min.items()):
        if key not in scores:
            problems.append(f"{key}: no score (result missing); needs at least {floor:g}")
        elif scores[key] < floor:
            problems.append(f"{key}: {scores[key]:g} is below the floor {floor:g}")
    for key, ceiling in sorted(gates.max.items()):
        if key not in scores:
            problems.append(f"{key}: no score (result missing); needs at most {ceiling:g}")
        elif scores[key] > ceiling:
            problems.append(f"{key}: {scores[key]:g} is above the ceiling {ceiling:g}")
    return problems
