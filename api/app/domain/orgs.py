"""The name of a new organization (task 2.3, ADR 0027). Pure."""

from __future__ import annotations

import unicodedata

ORG_NAME_MAX = 200  # characters, as `create_own_org` and the column have it


class InvalidOrgName(ValueError):
    """Safe to show: it does not repeat the name."""


def clean_org_name(raw: str) -> str:
    """`raw` without surrounding space, if it can be stored and seen."""
    name = raw.strip()
    if not name:
        raise InvalidOrgName("enter a name for the organization")
    if len(name) > ORG_NAME_MAX:
        raise InvalidOrgName(f"the name is longer than {ORG_NAME_MAX} characters")
    # Control characters and lone surrogates: Postgres refuses some, and none belongs in a name.
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in name):
        raise InvalidOrgName("the name has characters that cannot be used")
    # Letters, numbers, punctuation or symbols: not only invisible characters.
    if not any(unicodedata.category(c)[0] in "LNPS" for c in name):
        raise InvalidOrgName("the name has no visible character")
    return name
