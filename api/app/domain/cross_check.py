"""Compare what two OCR backends read from the same document (ADR 0024). Pure, no I/O.

A field is trusted only when both agree. A model's own certainty is not enough: it can misread a digit
with full confidence, and so can Tesseract, but two different readers rarely make the same mistake.
Disagreement is a blocking issue, so the document goes to a human, who sees the first backend's value.
"""

from __future__ import annotations

from app.domain.extraction import Issue
from app.domain.fields import ParsedDocument

DISAGREE = "backends_disagree"
UNREADABLE = "cross_check_unreadable"  # the second backend could not read the document at all


def _same(field: str, a: str | None, b: str | None) -> bool:
    if field == "vendor":  # a name: letter case and spacing are not a disagreement
        a, b = " ".join((a or "").casefold().split()), " ".join((b or "").casefold().split())
    return (a or None) == (b or None)  # dates, amounts and codes are already normalized by the parser


def disagreements(first: ParsedDocument, second: ParsedDocument) -> tuple[Issue, ...]:
    """One `backends_disagree` issue per field (and for the document type) that differs. A field both
    backends found missing agrees: the usual missing-field rules still apply to it."""
    issues = [
        Issue(a.name, DISAGREE)
        for a, b in zip(first.fields, second.fields, strict=True)
        if not _same(a.name, a.value, b.value)
    ]
    if first.doc_type != second.doc_type:
        issues.append(Issue("doc_type", DISAGREE))
    return tuple(issues)
