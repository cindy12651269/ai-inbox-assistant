"""Rules for internal identifiers that may be stored unmasked (e.g. in audit refs)."""

from __future__ import annotations

import re

from app.domain.pii import mask

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?")
# An actor named by a user id (`api.deps.Reviewer.actor`). A new kind of actor is added here by name.
_ACTOR_REF = re.compile(rf"reviewer:{_UUID.pattern}")


def is_uuid(value: str) -> bool:
    return bool(_UUID.fullmatch(value))


def is_actor_ref(value: str) -> bool:
    """True for exactly `reviewer:<uuid>`. Anything else an actor can be, such as an email address,
    is masked before it is stored."""
    return bool(_ACTOR_REF.fullmatch(value))


# Refs are identifiers, never free text: anything longer is refused before it reaches `mask`.
MAX_REF_LEN = 255


def is_safe_ref(value: str) -> bool:
    """True if `value` can be stored unmasked: a UUID, a `reviewer:<uuid>` actor, or text of at most
    MAX_REF_LEN characters that the PII masker leaves unchanged. The first two are matched in full,
    because a UUID with no letter a-f looks like a phone number to the masker."""
    if is_uuid(value) or is_actor_ref(value):
        return True
    return len(value) <= MAX_REF_LEN and mask(value) == value


def is_valid_ref_id(value: object) -> bool:
    """A UUID or a lowercase slug (1-64 chars) that contains no PII-looking digits."""
    if not isinstance(value, str):
        return False
    return is_uuid(value) or (bool(_SLUG.fullmatch(value)) and mask(value) == value)


def is_valid_org_id(value: object) -> bool:
    """An org id follows the `is_valid_ref_id` rule: it is stored unmasked in the audit trail."""
    return is_valid_ref_id(value)
