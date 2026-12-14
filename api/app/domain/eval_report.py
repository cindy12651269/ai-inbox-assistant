"""Score saved results and render `evals/report.md`. Pure: it never calls a model (ADR 0016)."""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from app.domain.eval_cases import ClassificationCase, RetrievalCase
from app.domain.eval_run import Result
from app.domain.ocr_eval import ITEMS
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
    if "baseline" in backend:  # its "tokens" are a word count, not a model's usage
        tokens, estimate = "none (no model)", "none (no model)"
    elif any(c.input_tokens is None or c.output_tokens is None for c in calls):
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


THRESHOLDS = tuple(round(0.05 * i, 2) for i in range(17))  # 0.00 to 0.80


def mode_key(mode: str, threshold: float) -> str:
    return f"{mode}@{threshold:.2f}"


def hits_and_abstentions(cases: Sequence[RetrievalCase], found: dict[str, list[str]]) -> tuple[int, int]:
    """Gold passages found, and unanswerable cases that got none. `found`: case id -> passages."""
    hits = sum(len(set(c.gold) & set(found[c.id])) for c in cases)
    return hits, sum(not c.gold and not found[c.id] for c in cases)


def best_thresholds(cases: Sequence[RetrievalCase], found: dict[str, dict[str, list[str]]]) -> list[float]:
    """On the dev cases only, by vector search: the values with the most gold passages in the top 3,
    then the most unanswerable cases left empty. Ascending."""
    scores = {
        t: hits_and_abstentions(cases, {c.id: found[c.id][mode_key("vector", t)] for c in cases})
        for t in THRESHOLDS
    }
    return [t for t in THRESHOLDS if scores[t] == max(scores.values())]


def choose_threshold(cases: Sequence[RetrievalCase], found: dict[str, dict[str, list[str]]]) -> float:
    """The lowest of the best values, the least likely to drop a match."""
    return best_thresholds(cases, found)[0]


def retrieval_metrics(cases: Sequence[RetrievalCase], found: dict[str, list[str]]) -> dict[str, str]:
    """hit@1, hit@3 and MRR over the cases with one answer or more; recall@3 over those with two;
    and the unanswerable ones that got no passage."""
    answerable = [c for c in cases if c.gold]
    ranks = [next((i for i, p in enumerate(found[c.id], 1) if p in c.gold), 0) for c in answerable]
    two = [c for c in cases if len(c.gold) > 1]
    none = [c for c in cases if not c.gold]
    mrr = sum(1 / r for r in ranks if r) / len(ranks) if ranks else 0
    return {
        "hit@1": share(sum(r == 1 for r in ranks), len(ranks)),
        "hit@3": share(sum(r > 0 for r in ranks), len(ranks)),
        "MRR": f"{mrr:.2f}",
        "recall@3, two passages": share(
            sum(len(set(c.gold) & set(found[c.id])) for c in two), sum(len(c.gold) for c in two)
        ),
        "no answer, nothing returned": share(sum(not found[c.id] for c in none), len(none)),
    }


def render_retrieval(
    cases: Sequence[RetrievalCase],
    dev: Sequence[RetrievalCase],
    results: Sequence[Result],
    dev_results: Sequence[Result],
) -> str:
    backends = sorted({r.backend for r in results})
    if not backends:
        return "## Retrieval\n\nNot run yet.\n"
    parts = [
        "## Retrieval\n",
        f"Top 3 of {len(cases)} emails. The minimum vector similarity was chosen on {len(dev)} separate "
        'dev emails, by vector search; "default" is the value the code had when the run was made.\n',
    ]
    kinds = list(dict.fromkeys(c.kind for c in cases if c.gold))
    for backend in backends:
        mine = {r.case_id: r.output for r in results if r.backend == backend}
        tuning = {r.case_id: r.output["found"] for r in dev_results if r.backend == backend}
        if set(mine) != {c.id for c in cases} or set(tuning) != {c.id for c in dev}:
            parts.append(f"### {backend}\n\nUnfinished.\n")
            continue
        best = best_thresholds(dev, tuning)
        chosen = best[0]
        default = next(iter(mine.values()))["default_threshold"]
        rows = [("full-text", "full-text", "full-text")]
        for label, threshold in (("default", default), ("tuned", chosen)):
            for mode in ("vector", "hybrid"):
                name = f"{mode}, {label} {threshold:.2f}"
                rows.append((name, mode, mode_key(mode, threshold)))
        metrics, by_kind = [], []
        for name, mode, key in rows:
            found = {i: output["found"][key] for i, output in mine.items()}
            latency = statistics.median(o["latency_ms"][mode] for o in mine.values())
            values = retrieval_metrics(cases, found)
            metrics.append([name, *values.values(), f"{latency:.0f} ms"])
            row = [name]
            for kind in kinds:
                of = [c for c in cases if c.kind == kind]
                row.append(share(*_found_of(of, found)))
            by_kind.append(row)
        header = ("Mode", *retrieval_metrics(cases, {c.id: [] for c in cases}), "Median latency")
        parts += [
            f"### {backend}\n",
            f"Dev emails: {len(best)} of the {len(THRESHOLDS)} values tried, from {best[0]:.2f} to "
            f'{best[-1]:.2f}, gave the same best result; "tuned" is the lowest of them.\n',
            table(header, metrics),
            "Gold passages in the top 3, by kind of query:\n",
            table(("Mode", *kinds), by_kind),
        ]
    return "\n".join(parts)


def _found_of(cases: Sequence[RetrievalCase], found: dict[str, list[str]]) -> tuple[int, int]:
    return hits_and_abstentions(cases, found)[0], sum(len(c.gold) for c in cases)


def render_citation(cases: Sequence[RetrievalCase], results: Sequence[Result]) -> str:
    by_id = {c.id: c for c in cases}
    backends = sorted({r.backend for r in results})
    if not backends:
        return "## Citation\n\nNot run yet.\n"
    rows, usage = [], []
    for backend in backends:
        mine = [r for r in results if r.backend == backend and r.case_id in by_id]
        cited = {r.case_id: set((r.output or {}).get("cited", [])) for r in mine}
        answerable = [r for r in mine if by_id[r.case_id].gold]
        none = [r for r in mine if not by_id[r.case_id].gold]
        rows.append(
            [
                backend,
                f"{len(mine)}/{len(cases)}",
                share(
                    sum(bool(cited[r.case_id] & set(by_id[r.case_id].gold)) for r in answerable),
                    len(answerable),
                ),
                share(
                    sum(bool(cited[r.case_id] - set(by_id[r.case_id].gold)) for r in answerable),
                    len(answerable),
                ),
                share(sum(bool(cited[r.case_id]) for r in none), len(none)),
                str(sum(r.output is None for r in mine)),
            ]
        )
        usage.append([backend, *usage_rows(backend, mine)])
    header = (
        "Backend",
        "Cases run",
        "Cites a gold passage",
        "Also cites another passage",
        "No answer, but cites",
        "No draft",
    )
    embedders = sorted({r.output["embedder"] for r in results if r.output and "embedder" in r.output})
    intro = f"The whole flow with hybrid retrieval ({', '.join(embedders)}) at the tuned similarity.\n"
    return "\n".join(["## Citation\n", intro, table(header, rows), table(("Backend", *USAGE_HEADER), usage)])


def render_documents(groups: dict[str, str], doc_types: dict[str, str], results: Sequence[Result]) -> str:
    """`groups` and `doc_types` are by file name. A failed document has every item wrong."""
    backends = sorted({r.backend for r in results})
    if not backends:
        return "## Document fields\n\nNot run yet.\n"
    summary, by_item, by_group, wrong = [], [], [], []
    kinds = sorted(set(doc_types.values()))
    names = list(dict.fromkeys(groups.values()))

    def accuracy(rows: Sequence[Result]) -> str:
        return share(sum(len(ITEMS) - len(r.output["wrong"]) for r in rows), len(ITEMS) * len(rows))

    for backend in backends:
        mine = [r for r in results if r.backend == backend and r.case_id in groups]
        skipped = sum(len(r.output["wrong"]) for r in mine if r.output["validated"])
        latency = statistics.median(r.output["latency_ms"] for r in mine)
        calls = [c for r in mine for c in r.calls]
        counts = [(c.input_tokens, c.output_tokens) for c in calls]
        if any(i is None or o is None for i, o in counts):
            tokens = "unknown"
        else:
            tokens = str(sum(i + o for i, o in counts))
        summary.append(
            [
                backend,
                f"{len(mine)}/{len(groups)}",
                accuracy(mine),
                *(accuracy([r for r in mine if doc_types[r.case_id] == k]) for k in kinds),
                share(sum(r.output["validated"] for r in mine), len(mine)),
                str(skipped),
                str(sum(r.output["failed"] for r in mine)),
                tokens,
                f"{latency / 1000:.2f} s",
                "$0",
            ]
        )
        by_item.append(
            [backend, *(share(sum(i not in r.output["wrong"] for r in mine), len(mine)) for i in ITEMS)]
        )
        by_group.append([backend, *(accuracy([r for r in mine if groups[r.case_id] == g]) for g in names)])
        for r in mine:
            if r.output["wrong"]:
                result = "validated (skipped review)" if r.output["validated"] else "sent to review"
                wrong.append([backend, r.case_id, ", ".join(r.output["wrong"]), result])
    header = (
        "Backend",
        "Cases run",
        "Field accuracy",
        *(f"{k} fields" for k in kinds),
        "Auto-validated",
        "Wrong values that skipped review",
        "Failed",
        "Tokens",
        "Median latency",
        "Paid",
    )
    parts = [
        "## Document fields\n",
        f"Each document has {len(ITEMS)} items: its fields and its type.\n",
        table(header, summary),
        "By item:\n",
        table(("Backend", *ITEMS), by_item),
        "By source:\n",
        table(("Backend", *names), by_group),
        "Documents with a wrong item:\n",
        table(("Backend", "Document", "Wrong items", "Result"), wrong) if wrong else "None.\n",
    ]
    return "\n".join(parts)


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
