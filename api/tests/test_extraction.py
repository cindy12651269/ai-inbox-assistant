import pytest

from app.domain.extraction import (
    FIELD_NAMES,
    DocType,
    ExtractedField,
    ExtractionStatus,
    status_for,
    validate,
    validate_document,
)

REQUIRED = {"vendor", "amount", "date"}
TYPES = {"amount": "amount", "date": "date"}


def fields(**overrides):
    base = {
        "vendor": ExtractedField("vendor", "Acme Supplies", 0.97),
        "amount": ExtractedField("amount", "1,250.00", 0.95),
        "date": ExtractedField("date", "2026-11-28", 0.93),
    }
    base.update(overrides)
    return [f for f in base.values() if f is not None]


def problems(result):
    return {(i.field, i.problem) for i in result.issues}


def test_clean_document_skips_review():
    result = validate(fields(), required=REQUIRED, types=TYPES)
    assert not result.needs_review


def test_missing_required_field():
    result = validate(fields(vendor=None), required=REQUIRED, types=TYPES)
    assert ("vendor", "missing") in problems(result)


def test_blank_value_counts_as_missing():
    result = validate(fields(vendor=ExtractedField("vendor", "  ", 0.99)), required=REQUIRED)
    assert ("vendor", "missing") in problems(result)


def test_low_confidence_routes_to_review():
    result = validate(fields(amount=ExtractedField("amount", "99.00", 0.6)), required=REQUIRED, types=TYPES)
    assert problems(result) == {("amount", "low_confidence")}


def test_bad_amount_and_date():
    result = validate(
        fields(
            amount=ExtractedField("amount", "-5", 0.99),
            date=ExtractedField("date", "28/11/2026", 0.99),
        ),
        required=REQUIRED,
        types=TYPES,
    )
    assert problems(result) == {("amount", "not_positive"), ("date", "not_iso_date")}


def test_non_numeric_amount():
    result = validate(fields(amount=ExtractedField("amount", "twelve", 0.99)), required=REQUIRED, types=TYPES)
    assert ("amount", "not_a_number") in problems(result)


# --- gaps closed in 1.6a -----------------------------------------------------------------------


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "sNaN"])
def test_non_finite_amounts_are_not_numbers(value):
    result = validate(fields(amount=ExtractedField("amount", value, 0.99)), required=REQUIRED, types=TYPES)
    assert problems(result) == {("amount", "not_a_number")}


def test_nan_confidence_counts_as_low():
    result = validate(fields(amount=ExtractedField("amount", "9.00", float("nan"))), required=REQUIRED)
    assert problems(result) == {("amount", "low_confidence")}


@pytest.mark.parametrize("value", ["20261128", "2026-W48-6", "2026-02-30"])
def test_only_dashed_calendar_dates_are_iso(value):
    result = validate(fields(date=ExtractedField("date", value, 0.99)), required=REQUIRED, types=TYPES)
    assert problems(result) == {("date", "not_iso_date")}


# --- invoice and quote rules --------------------------------------------------------------------


def document(confidence=0.95, **overrides):
    values = {
        "vendor": "Acme Supplies",
        "document_number": "INV-1",
        "issue_date": "2026-11-09",
        "due_date": "2026-12-09",
        "total": "1240.00",
        "currency": "USD",
        **overrides,
    }
    assert tuple(values) == FIELD_NAMES
    return [ExtractedField(n, v, confidence if v else 0.0, 1 if v else None) for n, v in values.items()]


@pytest.mark.parametrize(
    ("confidence", "status"),
    [
        (0.84, ExtractionStatus.NEEDS_REVIEW),
        (0.8499, ExtractionStatus.NEEDS_REVIEW),
        (0.85, ExtractionStatus.VALIDATED),
        (1.0, ExtractionStatus.VALIDATED),
    ],
)
def test_confidence_threshold_is_inclusive(confidence, status):
    assert status_for(validate_document(DocType.INVOICE, document(confidence))) is status


@pytest.mark.parametrize(
    ("doc_type", "overrides", "issue", "blocking"),
    [
        # Non-blocking issues still need a review: "non-blocking" is only about approving as is.
        (DocType.INVOICE, {"due_date": None}, ("due_date", "not_found"), False),
        (DocType.INVOICE, {"total": None}, ("total", "missing"), True),
        (DocType.INVOICE, {"vendor": None}, ("vendor", "missing"), True),
        (DocType.INVOICE, {"currency": "XXX"}, ("currency", "unknown_currency"), True),
        (DocType.INVOICE, {"due_date": "2026-11-08"}, ("due_date", "before_issue_date"), True),
        (DocType.UNKNOWN, {}, ("doc_type", "unknown"), True),
    ],
)
def test_every_issue_needs_review_blocking_or_not(doc_type, overrides, issue, blocking):
    result = validate_document(doc_type, document(**overrides))
    assert problems(result) == {issue}
    assert result.issues[0].blocking is blocking
    assert status_for(result) is ExtractionStatus.NEEDS_REVIEW


def test_low_confidence_is_non_blocking_and_needs_review():
    result = validate_document(DocType.INVOICE, document(0.5))
    assert not any(i.blocking for i in result.issues)
    assert status_for(result) is ExtractionStatus.NEEDS_REVIEW


def test_quote_without_valid_until_date_goes_to_review_but_is_not_blocked():
    result = validate_document(DocType.QUOTE, document(due_date=None))
    assert [(i.field, i.problem, i.blocking) for i in result.issues] == [("due_date", "not_found", False)]
    assert status_for(result) is ExtractionStatus.NEEDS_REVIEW
    assert status_for(validate_document(DocType.QUOTE, document())) is ExtractionStatus.VALIDATED
