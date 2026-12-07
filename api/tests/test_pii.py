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


def test_mask_obj_nested():
    from app.domain.pii import mask_obj

    data = {
        "actor": "ops@example.com",
        "items": [{"phone": "+1 (415) 555-0134"}, ("a@example.org", 3)],
        "ops@example.com": True,
    }
    assert mask_obj(data) == {
        "actor": "o***@example.com",
        "items": [{"phone": "*********34"}, ["a***@example.org", 3]],
        "o***@example.com": True,
    }


def test_mask_obj_passes_non_strings_through():
    from app.domain.pii import mask_obj

    assert mask_obj(None) is None
    assert mask_obj(42) == 42
    assert mask_obj(1.5) == 1.5
    assert mask_obj(False) is False


@pytest.mark.parametrize(
    "text",
    [
        "415–555–0134",
        "415—555—0134",
        "415‑555‑0134",
        "415/555-0134",
        "415·555·0134",
        "+1 415 – 555 – 0134",
        "415 - 555 - 0134",
    ],
)
def test_phone_with_unicode_dash_slash_or_dot_separators_is_masked(text):
    masked = mask(f"Call {text} today")
    assert "555" not in masked and masked.endswith("34 today")
