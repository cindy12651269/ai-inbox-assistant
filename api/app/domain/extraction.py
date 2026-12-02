"""Validate fields extracted from documents and decide what needs human review."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class ExtractedField:
    name: str
    value: str | None
    confidence: float  # 0.0 – 1.0


@dataclass(frozen=True)
class Issue:
    field: str
    problem: str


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
    if amount <= 0:
        return "not_positive"
    return None


def _check_date(value: str) -> str | None:
    try:
        date.fromisoformat(value)
    except ValueError:
        return "not_iso_date"
    return None


TYPE_CHECKS = {"amount": _check_amount, "date": _check_date}


def validate(
    fields: list[ExtractedField],
    *,
    required: set[str],
    types: dict[str, str] | None = None,
    min_confidence: float = 0.85,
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
        if f.confidence < min_confidence:
            issues.append(Issue(f.name, "low_confidence"))
        check = TYPE_CHECKS.get(types.get(f.name, ""))
        if check:
            problem = check(str(f.value))
            if problem:
                issues.append(Issue(f.name, problem))

    return ValidationResult(tuple(issues))
