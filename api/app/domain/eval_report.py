"""Score saved results and render `evals/report.md`. Pure: it never calls a model (ADR 0016)."""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.domain.eval_cases import ClassificationCase
from app.domain.eval_run import Result
from app.domain.triage import Category

# List prices in USD per 1M input and output tokens. A model that is not here gets no estimate.
PRICES = {"openai/gpt-oss-20b": (Decimal("0.17"), Decimal("0.36"))}
PRICE_SOURCE = "https://console.groq.com/docs/model/openai/gpt-oss-20b"
PRICE_DATE = date(2026, 12, 14)


def table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "".join("| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |\n" for row in lines)


def share(correct: int, total: int) -> str:
    return "n/a" if not total else f"{correct}/{total} ({100 * correct / total:.0f}%)"


def usage_rows(backend: str, results: Sequence[Result]) -> list[str]:
    """Tokens, median latency per case and cost of one backend's saved results."""
    calls = [c for r in results for c in r.calls]
    if any(c.input_tokens is None or c.output_tokens is None for c in calls):
        tokens, estimate = "unknown", "unknown"
    else:
        tokens_in = sum(c.input_tokens for c in calls)
        tokens_out = sum(c.output_tokens for c in calls)
        tokens = f"{tokens_in} in, {tokens_out} out"
        price = PRICES.get(backend)
        if price is None:
            estimate = "none (not a paid model)"
        else:
            usd = (price[0] * tokens_in + price[1] * tokens_out) / 1_000_000
            estimate = f"${usd:.4f} (estimate)"
    latency = statistics.median(sum(c.latency_ms for c in r.calls) for r in results)
    return [tokens, f"{latency / 1000:.2f} s", "$0", estimate]


USAGE_HEADER = ("Tokens", "Median latency per case", "Paid", "Measured tokens × Groq list price")


def render_classification(cases: Sequence[ClassificationCase], results: Sequence[Result]) -> str:
    by_id = {c.id: c for c in cases}
    backends = sorted({r.backend for r in results})
    if not backends:
        return "## Email classification\n\nNot run yet.\n"
    accuracy, usage, misses = [], [], []
    for backend in backends:
        mine = [r for r in results if r.backend == backend and r.case_id in by_id]
        right = {r.case_id for r in mine if _got(r, "category") == by_id[r.case_id].category.value}
        row = [backend, f"{len(mine)}/{len(cases)}", share(len(right), len(mine))]
        for category in Category:
            of = [r for r in mine if by_id[r.case_id].category is category]
            row.append(share(sum(r.case_id in right for r in of), len(of)))
        urgent = sum(_got(r, "urgency") == by_id[r.case_id].urgency.value for r in mine)
        accuracy.append([*row, share(urgent, len(mine))])
        usage.append([backend, *usage_rows(backend, mine)])
        for r in mine:
            if r.case_id not in right:
                case = by_id[r.case_id]
                got = _got(r, "category") or f"invalid ({r.error})"
                misses.append([backend, case.id, case.kind, case.category.value, got])
    header = ("Backend", "Cases run", "Category", *(c.value for c in Category), "Urgency")
    parts = [
        "## Email classification\n",
        table(header, accuracy),
        table(("Backend", *USAGE_HEADER), usage),
        "Wrong categories:\n",
        table(("Backend", "Case", "Kind", "Gold", "Got"), misses) if misses else "None.\n",
    ]
    return "\n".join(parts)


def _got(result: Result, key: str) -> str | None:
    return (result.output or {}).get(key)


def render(sections: Sequence[str], *, run_dates: str) -> str:
    head = f"""# v1 evaluation

Written by `python -m app.cli.eval --report-only` from the saved results in `evals/results/`
(run {run_dates}). All data is synthetic and was written by the author of the system; the sets are
small, so read one or two cases of difference as noise. See [README.md](README.md).

Cost: everything ran on free tiers or locally, so **$0 was paid**. The estimate column is measured
tokens × Groq's list price (input $0.17 and output $0.36 per 1M for `openai/gpt-oss-20b`,
[source]({PRICE_SOURCE}), checked {PRICE_DATE}). It is not a bill.
"""
    return "\n".join([head, *sections])
