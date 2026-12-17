"""Validate fields extracted from documents and decide what needs human review."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum

MIN_CONFIDENCE = 0.85


class DocType(StrEnum):
    INVOICE = "invoice"
    QUOTE = "quote"
    UNKNOWN = "unknown"


class ExtractionStatus(StrEnum):
    VALIDATED = "validated"  # no issue at all: skips the review queue
    NEEDS_REVIEW = "needs_review"  # at least one issue, blocking or not
    APPROVED = "approved"
    CORRECTED = "corrected"
    REJECTED = "rejected"


# Every extraction has exactly these fields, in this order. For a quote, due_date is "valid until".
FIELD_NAMES = ("vendor", "document_number", "issue_date", "due_date", "total", "currency")
REQUIRED_FIELDS = frozenset(FIELD_NAMES) - {"due_date"}
FIELD_TYPES = {"issue_date": "date", "due_date": "date", "total": "amount", "currency": "currency"}
CURRENCIES = frozenset(
    "AED AUD BRL CAD CHF CNY CZK DKK EUR GBP HKD HUF ILS INR JPY KRW MXN NOK NZD PLN SEK SGD THB TRY TWD"
    " USD ZAR".split()
)

# A human may accept these as they are. Anything else must be corrected before approval.
# This never decides whether a review is needed: every issue needs one.
MAX_FAILURES = 3  # unexpected errors on one document before it goes to a human (task 1.11)
REPEATED_FAILURE = "repeated_failure"  # the reason code of that hand-over, an issue of field "document"
NON_BLOCKING_PROBLEMS = frozenset({"low_confidence", "not_found"})


@dataclass(frozen=True)
class ExtractedField:
    name: str
    value: str | None
    confidence: float  # 0.0 – 1.0
    page: int | None = None  # source page, from 1; None when the field was not found


@dataclass(frozen=True)
class Issue:
    field: str
    problem: str

    @property
    def blocking(self) -> bool:
        return self.problem not in NON_BLOCKING_PROBLEMS


@dataclass(frozen=True)
class ValidationResult:
    issues: tuple[Issue, ...]

    @property
    def needs_review(self) -> bool:
        return bool(self.issues)


def _check_amount(value: str) -> str | None:
    try:
        amount = Decimal(value.replace(",", ""))
    except (InvalidOperation, AttributeError):
        return "not_a_number"
    if not amount.is_finite():  # "NaN" and "Infinity" parse as decimals
        return "not_a_number"
    if amount <= 0:
        return "not_positive"
    return None


def _parse_date(value: str) -> date | None:
    """Only YYYY-MM-DD: `fromisoformat` also accepts forms such as 20261128 and 2026-W48-6."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _check_date(value: str) -> str | None:
    return None if _parse_date(value) else "not_iso_date"


def _check_currency(value: str) -> str | None:
    return None if value in CURRENCIES else "unknown_currency"


TYPE_CHECKS = {"amount": _check_amount, "date": _check_date, "currency": _check_currency}


def validate(
    fields: list[ExtractedField],
    *,
    required: set[str] | frozenset[str],
    types: dict[str, str] | None = None,
    min_confidence: float = MIN_CONFIDENCE,
) -> ValidationResult:
    """Check required fields, field types and confidence. Any issue routes the document to review."""
    types = types or {}
    by_name = {f.name: f for f in fields}
    issues: list[Issue] = []

    for name in sorted(required):
        f = by_name.get(name)
        if f is None or f.value is None or not str(f.value).strip():
            issues.append(Issue(name, "missing"))

    for f in fields:
        if f.value is None or not str(f.value).strip():
            continue
        if not f.confidence >= min_confidence:  # written this way so that NaN counts as low
            issues.append(Issue(f.name, "low_confidence"))
        check = TYPE_CHECKS.get(types.get(f.name, ""))
        if check:
            problem = check(str(f.value))
            if problem:
                issues.append(Issue(f.name, problem))

    return ValidationResult(tuple(issues))


def validate_document(
    doc_type: DocType, fields: list[ExtractedField], *, doc_type_certain: bool = True
) -> ValidationResult:
    """The rules for an invoice or quote: `validate` plus document type and date checks."""
    issues = list(validate(fields, required=REQUIRED_FIELDS, types=FIELD_TYPES).issues)
    values = {f.name: f.value for f in fields}
    if doc_type is DocType.UNKNOWN:
        issues.append(Issue("doc_type", "unknown"))
    elif not doc_type_certain:
        issues.append(Issue("doc_type", "low_confidence"))
    if doc_type in (DocType.INVOICE, DocType.QUOTE) and not (values.get("due_date") or "").strip():
        # Some invoices have no due date, so a human may accept this; OCR may also have missed it.
        # On a quote the field is "valid until": a quote without it must not be validated unseen.
        issues.append(Issue("due_date", "not_found"))
    issued = _parse_date(values.get("issue_date") or "")
    due = _parse_date(values.get("due_date") or "")
    if issued and due and due < issued:
        issues.append(Issue("due_date", "before_issue_date"))
    return ValidationResult(tuple(issues))


def status_for(result: ValidationResult) -> ExtractionStatus:
    return ExtractionStatus.NEEDS_REVIEW if result.needs_review else ExtractionStatus.VALIDATED
