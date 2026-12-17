"""Contact memory rules (task 1.8, ADR 0020). Pure: no I/O.

A memory is one short fact about a contact, kept so that later drafts can use it: a preference, a
past decision, a human correction. It is stored masked and keyed by `contact_key`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from enum import StrEnum

from app.domain.pii import mask

MAX_TEXT = 500


class MemorySource(StrEnum):
    MESSAGE = "message"  # taken from a message
    REVIEW_EDIT = "review_edit"  # a reviewer's note when editing a draft
    MANUAL = "manual"  # written by a reviewer on purpose


class MemoryRefused(ValueError):
    """The memory is not allowed or not valid. The message never contains the text or an address."""


def contact_key(org_id: str, email: str) -> str:
    """The handle of a contact in the memory API: sha256 of the org and the lowercased address.

    PSEUDONYMOUS, NOT ANONYMOUS. The hash is unsalted, so anyone who can guess an address can check
    it against a key. It keeps addresses out of URLs, logs and audit rows; it does not hide who a
    memory is about from someone who already has a list of addresses.
    """
    return hashlib.sha256(f"{org_id}:{email.strip().lower()}".encode()).hexdigest()


def clean_text(text: str) -> str:
    """The text as stored: trimmed, 1 to MAX_TEXT characters, personal data masked."""
    text = text.strip()
    if not text:
        raise MemoryRefused("a memory needs some text")
    if len(text) > MAX_TEXT:
        raise MemoryRefused(f"a memory is at most {MAX_TEXT} characters")
    return mask(text)


def may_remember(
    source: MemorySource, *, has_contact: bool, consents: Iterable[str], opted_out: bool
) -> bool:
    """SPEC.md has consent rules for sending only; it says nothing about storing facts on a sender
    (ADR 0020). So the safe reading: a reviewer may always write a memory on purpose; anything else
    needs a recorded contact who has consented on some channel and has not opted out."""
    if source is MemorySource.MANUAL:
        return True
    return has_contact and not opted_out and any(True for _ in consents)
