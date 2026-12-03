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
