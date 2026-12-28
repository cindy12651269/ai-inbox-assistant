"""The name of a new organization (task 2.3, ADR 0027)."""

from __future__ import annotations

import pytest

from app.domain.orgs import ORG_NAME_MAX, InvalidOrgName, clean_org_name


@pytest.mark.parametrize("name", ["Acme", "  Acme  ", "清潔公司", "A & B, Ltd.", "x" * ORG_NAME_MAX])
def test_a_name_is_trimmed_and_kept(name):
    assert clean_org_name(name) == name.strip()


@pytest.mark.parametrize(
    "name", ["", " \t\n", "x" * (ORG_NAME_MAX + 1), "a\x00b", "a\tb", "a\ud800", "\u200b", "\u0301"]
)
def test_a_name_that_cannot_be_stored_or_seen_is_refused(name):
    with pytest.raises(InvalidOrgName):
        clean_org_name(name)
