"""Which saved results no longer match the prompts (task 2.22, #104). Offline: no model call.

A saved result carries the fingerprint of everything that could change the answer. This recomputes
that fingerprint from the current prompts and cases, with the settings the model was recorded with
(`evals/recorded.json`), and lists the results whose fingerprint differs: a prompt or a model
setting changed without a new recording.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from app.cli.eval import SENDER
from app.cli.eval_retrieval import load
from app.domain.eval_cases import ClassificationCase, parse_jsonl
from app.domain.eval_report import choose_threshold
from app.domain.eval_run import Result, fingerprint
from app.flow import prompts
from app.flow.state import MessageView

BASELINES = {"keyword-baseline-v1", "hashing-baseline-v1"}


def _results(evals: Path, suite: str) -> list[Result]:
    return [Result.model_validate(r) for r in json.loads((evals / "results" / f"{suite}.json").read_text())]


def _config(evals: Path, backend: str) -> tuple[object, ...] | None:
    """The settings a backend was recorded with, in the order `Runner.mark` fingerprints them."""
    if backend == "keyword-baseline-v1":
        return None
    recorded = json.loads((evals / "recorded.json").read_text()).get(backend)
    if recorded is None:
        raise KeyError(f"{backend} has saved results but no entry in evals/recorded.json")
    return (recorded["reasoning_effort"], recorded["max_output_tokens"], recorded["provider"])


def _view(subject: str, body: str) -> MessageView:
    return MessageView(uuid.uuid4(), "eval", SENDER, subject, body)


def stale_results(evals: Path) -> list[str]:
    """`suite/backend/case` of every classification or citation result recorded with other prompts."""
    problems: list[str] = []
    cases = {c.id: c for c in parse_jsonl(ClassificationCase, (evals / "classification.jsonl").read_text())}
    for r in _results(evals, "classification"):
        view = _view(cases[r.case_id].subject, cases[r.case_id].body)
        expected = fingerprint(
            r.backend,
            _config(evals, r.backend),
            prompts.CLASSIFY_SYSTEM,
            prompts.URGENCY_SYSTEM,
            prompts.email_section(view),
        )
        if expected != r.fingerprint:
            problems.append(f"classification/{r.backend}/{r.case_id}")

    dev = load(evals, "retrieval_dev")
    reported = {c.id: c for c in load(evals, "retrieval")}
    kb_text = (evals / "kb.jsonl").read_text()
    for r in _results(evals, "citation"):
        embedder = (r.output or {}).get("embedder")
        if embedder is None:  # the flow failed before a draft: no embedder was recorded
            embedder = "hashing-baseline-v1" if r.backend in BASELINES else "nomic-embed-text"
        found = {
            d.case_id: d.output["found"] for d in _results(evals, "retrieval_dev") if d.backend == embedder
        }
        threshold = choose_threshold(dev, found)
        case = reported[r.case_id]
        expected = fingerprint(
            r.backend,
            _config(evals, r.backend),
            prompts.CLASSIFY_SYSTEM,
            prompts.URGENCY_SYSTEM,
            prompts.DRAFT_SYSTEM,
            prompts.email_section(_view(case.subject, case.body)),
            embedder,
            threshold,
            kb_text,
        )
        if expected != r.fingerprint:
            problems.append(f"citation/{r.backend}/{r.case_id}")
    return problems
