"""CI gates on the eval (task 2.22, ADR 0017). Offline: no model, no network, no database.

Two kinds of check. The saved results in `evals/results/` must keep their schema and their scores;
and the keyword baseline is run again on the committed cases, so a code change that makes it worse
fails here too (the hashing-retrieval rerun is in `test_postgres_eval.py`).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.cli import eval as eval_cli
from app.cli import eval_retrieval
from app.cli.eval_pacing import Pacer
from app.config import Settings
from app.domain import eval_gates as gates
from app.domain.eval_cases import ClassificationCase, parse_jsonl
from app.domain.eval_run import Result, Spend
from app.llm import keyword
from app.llm.keyword import KeywordLLM

EVALS = eval_cli.EVALS_DIR
SUITES = ("classification", "retrieval", "retrieval_dev", "citation", "documents")
GATES = gates.Gates.model_validate_json((EVALS / "gates.json").read_text())


def saved(suite: str) -> list[Result]:
    return [Result.model_validate(r) for r in json.loads((EVALS / "results" / f"{suite}.json").read_text())]


def classification_cases() -> tuple[ClassificationCase, ...]:
    return parse_jsonl(ClassificationCase, (EVALS / "classification.jsonl").read_text())


def all_scores(results: dict[str, list[Result]]) -> dict[str, float]:
    reported = eval_retrieval.load(EVALS, "retrieval")
    return (
        gates.classification_scores(classification_cases(), results["classification"])
        | gates.retrieval_scores(reported, results["retrieval"])
        | gates.citation_scores(reported, results["citation"])
        | gates.document_scores(results["documents"])
    )


@pytest.fixture(scope="module")
def saved_scores():
    return all_scores({s: saved(s) for s in SUITES})


# --- the saved results -------------------------------------------------------------------------


@pytest.mark.parametrize("suite", SUITES)
def test_saved_results_keep_their_schema(suite):
    results = saved(suite)  # extra="forbid": an added, renamed or retyped field fails here
    assert results
    pairs = [(r.backend, r.case_id) for r in results]
    assert len(pairs) == len(set(pairs)), "one result per backend and case"


def test_saved_spend_keeps_its_schema():
    rows = json.loads((EVALS / "results" / "spend.json").read_text())
    assert [Spend.model_validate(r) for r in rows]


@pytest.mark.parametrize(("suite", "cases"), [("retrieval", "retrieval"), ("retrieval_dev", "retrieval_dev")])
def test_saved_retrieval_results_name_known_cases(suite, cases):
    known = {c.id for c in eval_retrieval.load(EVALS, cases)}
    assert {r.case_id for r in saved(suite)} <= known


def test_saved_classification_results_name_known_cases():
    assert {r.case_id for r in saved("classification")} <= {c.id for c in classification_cases()}


def test_every_gate_is_met_by_the_saved_results(saved_scores):
    assert gates.check(GATES, saved_scores) == []


def test_every_gated_score_exists(saved_scores):
    assert set(GATES.min) | set(GATES.max) <= set(saved_scores)


def test_gates_are_below_the_baseline_not_above():
    """A gate set above today's score would fail on the first run; one far below catches nothing."""
    assert all(v >= 0 for v in [*GATES.min.values(), *GATES.max.values()])
    assert all(v == 0 for v in GATES.max.values())  # no wrong value may skip review, no document may fail


# --- a worsened result fails -------------------------------------------------------------------


def worsen(results: list[Result], backend: str, *, change: dict[str, str], count: int) -> list[Result]:
    """The first `count` cases of one backend answer with `change` merged into their output."""
    out, left = [], count
    for r in results:
        if r.backend == backend and left and r.output:
            r, left = r.model_copy(update={"output": {**r.output, **change}}), left - 1
        out.append(r)
    return out


def test_a_worse_model_recording_fails_the_gate():
    results = {s: saved(s) for s in SUITES}
    results["classification"] = worsen(
        results["classification"], "openai/gpt-oss-20b", change={"category": "other"}, count=8
    )
    problems = gates.check(GATES, all_scores(results))
    assert any(p.startswith("classification/openai/gpt-oss-20b/category:") for p in problems)


def test_one_missed_case_is_tolerated():
    """The gates leave one case of room: a one-case wobble in a small category is noise."""
    results = {s: saved(s) for s in SUITES}
    one = next(r for r in results["classification"] if r.backend == "keyword-baseline-v1" and r.output)
    wrong = "complaint" if one.output["category"] != "complaint" else "quote"
    results["classification"] = [
        r.model_copy(update={"output": {**r.output, "category": wrong}}) if r is one else r
        for r in results["classification"]
    ]
    assert gates.check(GATES, all_scores(results)) == []


def test_worse_retrieval_fails_the_gate():
    results = {s: saved(s) for s in SUITES}
    results["retrieval"] = [
        r.model_copy(update={"output": {**r.output, "found": {m: [] for m in r.output["found"]}}})
        if r.backend == "hashing-baseline-v1"
        else r
        for r in results["retrieval"]
    ]
    problems = gates.check(GATES, all_scores(results))
    assert any("hashing-baseline-v1/full-text/hit@3" in p for p in problems)


def test_a_document_that_skips_review_with_a_wrong_value_fails_the_gate():
    results = {s: saved(s) for s in SUITES}
    results["documents"] = [
        r.model_copy(update={"output": {**r.output, "wrong": ["total"], "validated": True}})
        if r is results["documents"][0]
        else r
        for r in results["documents"]
    ]
    problems = gates.check(GATES, all_scores(results))
    assert any("wrong_skipped_review" in p for p in problems)


def test_a_deleted_result_fails_the_gate():
    results = {s: saved(s) for s in SUITES}
    results["documents"] = [r for r in results["documents"] if r.backend != "tesseract"]
    problems = gates.check(GATES, all_scores(results))
    assert any("documents/tesseract" in p and "missing" in p for p in problems)


def test_a_broken_schema_fails():
    row = json.loads((EVALS / "results" / "classification.json").read_text())[0]
    with pytest.raises(ValueError):
        Result.model_validate({**row, "accuracy": 1.0})
    with pytest.raises(ValueError):
        Result.model_validate({k: v for k, v in row.items() if k != "fingerprint"})
    assert Result.model_validate({**row, "at": datetime.now(UTC).isoformat()})


# --- the keyword baseline, run again ----------------------------------------------------------


def run_keyword_baseline(tmp_path) -> dict[str, float]:
    store = eval_cli.Store(tmp_path)
    runner = eval_cli.Runner(KeywordLLM(), Settings.from_env({}), store, None, pacer=Pacer(0))
    eval_cli.run_classification(runner, classification_cases())
    return gates.classification_scores(classification_cases(), store.results("classification"))


def baseline_problems(scores: dict[str, float]) -> list[str]:
    mine = {k: v for k, v in GATES.min.items() if k.startswith("classification/keyword-baseline-v1/")}
    return gates.check(gates.Gates(min=mine), scores)


def test_the_keyword_baseline_still_meets_its_gates(tmp_path):
    assert baseline_problems(run_keyword_baseline(tmp_path)) == []


def test_a_worsened_keyword_baseline_fails_the_gate(tmp_path, monkeypatch):
    nothing = {category: ("no-such-word",) for category in keyword._CATEGORY_KEYWORDS}
    monkeypatch.setattr(keyword, "_CATEGORY_KEYWORDS", nothing)  # no email is recognised any more
    problems = baseline_problems(run_keyword_baseline(tmp_path))
    assert any("keyword-baseline-v1/category" in p for p in problems)


# --- prompts changed without a new recording (#104) -------------------------------------------


def test_every_saved_result_matches_the_current_prompts():
    from app.cli.eval_stale import stale_results

    stale = stale_results(EVALS)
    assert not stale, (
        "a prompt or model setting changed since these results were recorded; run "
        f"`python -m app.cli.eval` and commit evals/results/: {stale[:5]} ({len(stale)} in all)"
    )


@pytest.mark.parametrize("name", ["CLASSIFY_SYSTEM", "URGENCY_SYSTEM", "DRAFT_SYSTEM"])
def test_a_changed_prompt_is_caught(monkeypatch, name):
    from app.cli.eval_stale import stale_results
    from app.flow import prompts

    monkeypatch.setattr(prompts, name, getattr(prompts, name) + " Also be brief.")
    assert stale_results(EVALS)


def test_a_changed_model_setting_is_caught(tmp_path):
    import shutil

    from app.cli.eval_stale import stale_results

    shutil.copytree(EVALS, tmp_path / "evals", ignore=shutil.ignore_patterns("documents"))
    recorded = tmp_path / "evals" / "recorded.json"
    recorded.write_text(recorded.read_text().replace('"low"', '"high"'))
    assert stale_results(tmp_path / "evals")
