import pytest

from app.domain.pii import mask


def test_email_masked_keeps_domain():
    assert mask("contact jane.doe@example.com today") == "contact j***@example.com today"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("call +1 (415) 555-0134", "call *********34"),
        ("tel 0912-345-678", "tel ********78"),
    ],
)
def test_phone_masked_keeps_last_two(raw, expected):
    assert mask(raw) == expected


def test_long_id_masked():
    assert mask("ID A123456789 on file") == "ID ********** on file"


def test_short_numbers_untouched():
    assert mask("Order 1234 for $250 on 2026-12-03") == "Order 1234 for $250 on 2026-12-03"


def test_empty_text():
    assert mask("") == ""
