"""Write `app/fixtures/eval_summary.json` from `evals/results/` (task 2.4, ADR 0028).

The API image is built from `api/` alone and has no `evals/`, so the usage page reads this copy of
the main numbers. A test fails when the copy and the results differ.

Usage, from `api/`:  python -m app.cli.eval_summary
"""

from __future__ import annotations

import json
from pathlib import Path

from app.cli.eval import EVALS_DIR
from app.domain.eval_cases import ClassificationCase, RetrievalCase, parse_jsonl
from app.domain.eval_run import Result
from app.domain.eval_summary import summarize

OUT = Path(__file__).resolve().parents[1] / "fixtures" / "eval_summary.json"
SUITES = ("classification", "retrieval", "citation", "documents")


def build(evals: Path = EVALS_DIR) -> str:
    results = {
        suite: [
            Result.model_validate(r) for r in json.loads((evals / "results" / f"{suite}.json").read_text())
        ]
        for suite in SUITES
    }
    numbers = summarize(
        parse_jsonl(ClassificationCase, (evals / "classification.jsonl").read_text()),
        parse_jsonl(RetrievalCase, (evals / "retrieval.jsonl").read_text()),
        results,
    )
    return json.dumps([n.model_dump() for n in numbers], indent=1) + "\n"


def main() -> None:
    OUT.write_text(build())
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
