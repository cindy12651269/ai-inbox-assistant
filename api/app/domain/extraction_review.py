"""Human review of extracted fields (ADR 0009, ADR 0013). Pure.

    needs_review ──approve──▶ approved
         │ ───────correct──▶ corrected
         └────────reject───▶ rejected

    validated ───reopen───▶ needs_review

`validated` skipped the queue, so a reviewer may put it back. Approved, corrected and rejected are
final.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.domain.drafts import is_reviewer
from app.domain.extraction import DocType, ExtractedField, ExtractionStatus, Issue, validate_document
from app.domain.fields import MAX_VALUE_CHARS


class ReviewAction(StrEnum):
    APPROVE = "approve"
    CORRECT = "correct"  # fix fields and approve
    REJECT = "reject"
    REOPEN = "reopen"  # put a validated extraction into the queue


# action -> (the only status it starts from, the status it leads to)
_TRANSITIONS = {
    ReviewAction.APPROVE: (ExtractionStatus.NEEDS_REVIEW, ExtractionStatus.APPROVED),
    ReviewAction.CORRECT: (ExtractionStatus.NEEDS_REVIEW, ExtractionStatus.CORRECTED),
    ReviewAction.REJECT: (ExtractionStatus.NEEDS_REVIEW, ExtractionStatus.REJECTED),
    ReviewAction.REOPEN: (ExtractionStatus.VALIDATED, ExtractionStatus.NEEDS_REVIEW),
}


class ReviewNotAllowed(ValueError):
    """The action is not allowed from this status, or not by this actor."""


class InvalidCorrection(ValueError):
    """The correction itself is unusable. The message never quotes a value."""


def review_target(status: ExtractionStatus, action: ReviewAction, actor: str) -> ExtractionStatus:
    if not is_reviewer(actor):
        raise ReviewNotAllowed(f"only a reviewer may {action.value} an extraction")
    source, target = _TRANSITIONS[action]
    if status is not source:
        raise ReviewNotAllowed(f"cannot {action.value} an extraction that is {status.value}")
    return target


def blocking(issues: Iterable[Issue]) -> list[Issue]:
    return [i for i in issues if i.blocking]


# `validate` strips commas, so "2.315,50" would pass as 2.3155. A person types a plain number instead.
_PLAIN_AMOUNT = re.compile(r"-?[0-9]{1,15}(?:\.[0-9]{1,2})?")
_UPPERCASE = frozenset({"currency", "document_number"})


@dataclass(frozen=True)
class Correction:
    doc_type: DocType
    fields: tuple[ExtractedField, ...]
    issues: tuple[Issue, ...]
    changed: tuple[str, ...]  # names only, "doc_type" included


def _clean(name: str, value: str | None) -> str | None:
    text = " ".join((value or "").split())
    if not text:
        return None
    if len(text) > MAX_VALUE_CHARS:
        raise InvalidCorrection(f"{name} must be at most {MAX_VALUE_CHARS} characters")
    if not text.isprintable():  # control characters; Postgres cannot store a NUL
        raise InvalidCorrection(f"{name} contains characters that are not allowed")
    return text.upper() if name in _UPPERCASE else text


def apply_corrections(
    doc_type: DocType,
    fields: Iterable[ExtractedField],
    corrections: Mapping[str, str | None],
    *,
    new_doc_type: DocType | None = None,
    doc_type_certain: bool = True,
) -> Correction:
    """Replace the given values and validate the whole document again.

    A changed field gets confidence 1.0 and no page, because the value came from a person. A value
    sent unchanged is ignored, so a form may send every field. None or blank clears a field.
    """
    fields = list(fields)
    if unknown := set(corrections) - {f.name for f in fields}:
        raise InvalidCorrection(f"unknown field(s): {len(unknown)}")
    if not corrections and new_doc_type is None:
        raise InvalidCorrection("no corrections given")
    out: list[ExtractedField] = []
    changed: list[str] = []
    for f in fields:
        # Compare before cleaning: OCR text may hold characters a person may not send.
        sent = corrections.get(f.name, f.value)
        value = f.value if sent == f.value else _clean(f.name, sent)
        if value == f.value:
            out.append(f)
            continue
        changed.append(f.name)
        out.append(ExtractedField(f.name, value, 1.0 if value is not None else 0.0))
    if new_doc_type is not None and new_doc_type is not doc_type:
        changed.append("doc_type")
        doc_type, doc_type_certain = new_doc_type, True

    issues = list(validate_document(doc_type, out, doc_type_certain=doc_type_certain).issues)
    total = next((f.value for f in out if f.name == "total"), None)
    if "total" in changed and total is not None and not _PLAIN_AMOUNT.fullmatch(total):
        issues.append(Issue("total", "not_plain_amount"))
    return Correction(doc_type, tuple(out), tuple(issues), tuple(changed))
