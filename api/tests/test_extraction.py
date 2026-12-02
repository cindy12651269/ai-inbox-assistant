from app.domain.extraction import ExtractedField, validate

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
