import pytest

from app.domain.ids import is_safe_ref, is_uuid, is_valid_org_id


def test_is_uuid():
    assert is_uuid("12345678-abcd-4def-8abc-def012345678")
    assert not is_uuid("12345678-abcd-4def-8abc-def01234567")
    assert not is_uuid("x12345678-abcd-4def-8abc-def012345678")


@pytest.mark.parametrize(
    "value", ["demo", "acme-plumbing", "org_2", "a", "12345678-abcd-4def-8abc-def012345678"]
)
def test_valid_org_ids(value):
    assert is_valid_org_id(value)


@pytest.mark.parametrize(
    "value", [None, 5, "", "Demo", "a@example.com", "x y", "-a", "a-", "12345678", "x" * 65, "café"]
)
def test_invalid_org_ids(value):
    assert not is_valid_org_id(value)


def test_is_safe_ref():
    assert is_safe_ref("fake-001")
    assert is_safe_ref("18c2f3a4b5d6e7f8")  # a Gmail-style hex id
    assert is_safe_ref("12345678-abcd-4def-8abc-def012345678")
    assert not is_safe_ref("bob@example.org")
    assert not is_safe_ref("0912-345-678")


DIGITS_UUID = "12345678-1234-1234-1234-123456789012"  # a real UUID may hold no letter a-f


def test_a_reviewer_ref_with_a_digits_only_uuid_is_safe():
    assert is_safe_ref(f"reviewer:{DIGITS_UUID}")
    assert is_safe_ref("reviewer:ABCDEF12-abcd-4def-8abc-def012345678")


@pytest.mark.parametrize(
    "value",
    [
        f"reviewer:{DIGITS_UUID}3",  # extra text after
        f"reviewer:{DIGITS_UUID} 0912345678",
        f"reviewer:{DIGITS_UUID}\n",
        f"xreviewer:{DIGITS_UUID}",  # extra text before
        f"customer:{DIGITS_UUID}",  # not a known actor prefix
        f"reviewer: {DIGITS_UUID}",
        "reviewer:12345678123412341234123456789012",  # digits without the UUID shape
        "reviewer:1234-5678-1234-1234-123456789012",
        "reviewer:0912345678",  # a phone number
        "reviewer:4111 1111 1111 1111",  # a card number
        "4111-1111-1111-1111",
    ],
)
def test_anything_else_with_long_digits_is_still_refused(value):
    assert not is_safe_ref(value)
