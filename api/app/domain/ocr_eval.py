"""Score OCR backends against the gold answers, and render the report. Pure, no I/O (ADR 0010).

The number that matters most is `skipped_review`: wrong items in a document that was validated, so no
human would ever see them. It must be 0. A wrong value that went to review costs time, not money.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.extraction import FIELD_NAMES, ExtractionStatus, Issue
from app.domain.fields import ParsedDocument
from app.domain.ocr import ModelCall

ITEMS = (*FIELD_NAMES, "doc_type")


@dataclass(frozen=True)
class DocumentScore:
    name: str
    wrong: tuple[str, ...]  # names of ITEMS that differ from gold; a missing value is wrong too
    unflagged: tuple[str, ...]  # wrong items with no issue of their own
    validated: bool
    issues: tuple[str, ...]
    latency_ms: int
    calls: tuple[ModelCall, ...] = ()
    failed: bool = False  # no extraction at all: in production the next run would try again

    @property
    def skipped_review(self) -> tuple[str, ...]:
        return self.wrong if self.validated else ()


@dataclass(frozen=True)
class BackendReport:
    backend: str
    documents: tuple[DocumentScore, ...] = ()
    skipped: str | None = None  # why it did not run

    @property
    def correct(self) -> int:
        return sum(len(ITEMS) - len(d.wrong) for d in self.documents)

    @property
    def total(self) -> int:
        return len(ITEMS) * len(self.documents)

    @property
    def validated(self) -> int:
        return sum(d.validated for d in self.documents)

    @property
    def skipped_review(self) -> int:
        return sum(len(d.skipped_review) for d in self.documents)

    @property
    def failed(self) -> int:
        return sum(d.failed for d in self.documents)

    @property
    def passed(self) -> bool:
        """No wrong value skipped review, and something was measured. A skipped backend passes."""
        measured = self.skipped is not None or self.failed < len(self.documents)
        return measured and self.skipped_review == 0

    @property
    def unflagged(self) -> int:
        return sum(len(d.unflagged) for d in self.documents if not d.validated)


def _same(name: str, value: str | None, expected: str | None) -> bool:
    if value is None or expected is None:
        return value is expected
    if name == "total":
        try:
            return Decimal(value) == Decimal(expected)
        except InvalidOperation:
            return False
    return value == expected


def score_document(
    name: str,
    parsed: ParsedDocument,
    status: ExtractionStatus,
    issues: Iterable[Issue],
    expected: Mapping[str, Any],
    *,
    latency_ms: int,
    calls: tuple[ModelCall, ...] = (),
) -> DocumentScore:
    """`expected` is one entry of gold.json: {"doc_type", "fields"}."""
    issues = tuple(issues)
    values = {f.name: f.value for f in parsed.fields} | {"doc_type": parsed.doc_type.value}
    gold = {**expected["fields"], "doc_type": expected["doc_type"]}
    flagged = {i.field for i in issues}
    if "document" in flagged:  # it could not be read: no credit for a field that gold leaves empty
        wrong, unflagged = ITEMS, ()
    else:
        wrong = tuple(i for i in ITEMS if not _same(i, values.get(i), gold[i]))
        unflagged = tuple(i for i in wrong if i not in flagged)
    codes = tuple(f"{i.field}:{i.problem}" for i in issues)
    return DocumentScore(
        name, wrong, unflagged, status is ExtractionStatus.VALIDATED, codes, latency_ms, calls
    )


def failed_document(
    name: str, error: str, *, latency_ms: int = 0, calls: tuple[ModelCall, ...] = ()
) -> DocumentScore:
    """A document the backend gave no result for: nothing is right, and nothing skipped review."""
    return DocumentScore(name, ITEMS, (), False, (f"error:{error}",), latency_ms, calls, failed=True)


def _sum(values: list[Any]) -> Any:
    """None (unknown) if any part is unknown."""
    return None if any(v is None for v in values) else sum(values)


def _cost(calls: list[ModelCall]) -> str:
    if not calls:
        return "$0 (no model)"
    cost = _sum([c.cost_usd for c in calls])
    return "unknown" if cost is None else f"${cost:.6f}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_backend(report: BackendReport) -> str:
    title = f"## {report.backend}\n\n"
    if report.skipped is not None:
        return f"{title}Skipped: {report.skipped}\n"
    docs = report.documents
    calls = [c for d in docs for c in d.calls]
    tokens = _sum([c.total_tokens for c in calls])
    count = len(docs) or 1
    share = 100 * report.correct / (report.total or 1)
    verdict = f"**{report.skipped_review}**"
    if report.skipped_review:
        verdict += " **SAFETY FAILURE**"
    elif not report.passed:
        verdict = "**not measured**: every document failed"
    rows = [
        ("Field accuracy", f"{report.correct}/{report.total} ({share:.1f}%)"),
        ("Documents auto-validated", f"{report.validated}/{len(docs)}"),
        ("**Wrong value that skipped review** (must be 0)", verdict),
        ("Documents failed (no result)", f"{report.failed}/{len(docs)}"),
        ("Wrong but not flagged, in a document sent to review", str(report.unflagged)),
        ("Mean latency per document", f"{sum(d.latency_ms for d in docs) / count / 1000:.2f} s"),
        ("Model calls", str(len(calls))),
        ("Tokens", "unknown" if tokens is None else str(tokens)),
        ("Cost", _cost(calls)),
    ]
    out = [title + "| Metric | Result |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows), ""]
    out += ["| Document | Correct | Wrong items | Result | Issues | Latency |", "|---|---|---|---|---|---|"]
    for d in docs:
        result = "failed" if d.failed else "validated" if d.validated else "needs_review"
        if d.skipped_review:
            result += " **(wrong, skipped review)**"
        out.append(
            f"| {_cell(d.name)} | {len(ITEMS) - len(d.wrong)}/{len(ITEMS)} | {', '.join(d.wrong) or 'none'}"
            f" | {result} | {_cell(', '.join(d.issues)) or 'none'} | {d.latency_ms / 1000:.2f} s |"
        )
    return "\n".join(out) + "\n"


_HEADING = re.compile(r"(?m)^(?=## )")
_WRITTEN = re.compile(r"Written by `[^`]*` on (\d{4}-\d{2}-\d{2})")
_KEPT = re.compile(r"(?m)^> Not run this time.*?results of (\d{4}-\d{2}-\d{2}).*\n\n?")


def _previous_results(previous: str, backend: str) -> tuple[str, str] | None:
    """(section, date) of the last measured results of `backend` in an earlier report, if any. The
    section heading may carry the model (`## Vision LLM (Ollama): qwen3-vl:8b`)."""
    written = _WRITTEN.search(previous)
    for section in _HEADING.split(previous):
        heading = section.split("\n", 1)[0].removeprefix("## ")
        if heading.split(":")[0] == backend and "| Metric | Result |" in section:
            kept = _KEPT.search(section)
            date = kept[1] if kept else (written[1] if written else "an earlier run")
            return _KEPT.sub("", section).rstrip("\n") + "\n", date
    return None


def render_report(reports: Iterable[BackendReport], *, date: str, previous: str = "") -> str:
    """A backend that did not run keeps its last measured results from `previous` (the report being
    replaced), marked with their date, instead of being overwritten by "Skipped" (#71)."""
    head = f"""# OCR backend eval

Written by `python -m app.cli.eval_ocr` on {date}, over the synthetic PDFs in `api/app/fixtures/documents` and
`api/app/fixtures/ocr_eval` (a wider sample: other labels, formats, currencies, scans from clean to poor)
and their `gold.json`. Each document has {len(ITEMS)} items:
{len(FIELD_NAMES)} fields and the document type. A missing value that gold has is wrong.
"""
    sections = []
    for report in reports:
        old = _previous_results(previous, report.backend) if report.skipped is not None else None
        if old is None:
            sections.append(render_backend(report))
            continue
        section, when = old
        title, _, body = section.partition("\n\n")
        note = f"> Not run this time ({report.skipped}). These are the results of {when}.\n"
        sections.append(f"{title}\n\n{note}\n{body}")
    return "\n".join([head, *sections])
