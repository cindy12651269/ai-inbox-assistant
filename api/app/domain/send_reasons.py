"""The codes that say why a reply did not leave, or not yet (#186). Pure.

The audit key `reason` also holds what reviewers type, so it is never shown. `reason_code` holds one of
these and nothing else, so it may be.
"""

from __future__ import annotations

from app.domain.consent import CONTACT_PAUSED, ORG_PAUSED, Channel

SEND_REASONS = frozenset(
    {
        # someone stopped it, or the contact has not agreed (`domain.consent`)
        *(ORG_PAUSED, CONTACT_PAUSED, "opted_out", "no_contact"),
        *(f"no_consent_{channel.value}" for channel in Channel),
        # not at this time
        *("invalid_timezone", "frequency_limit", "quiet_hours"),
        # a queued send that ended (`send.queue`)
        *("expired", "draft_changed", "not_a_member", "hash_mismatch"),
        # not from this mailbox (`send.service`)
        *("unverified_sender", "mailbox_unknown", "wrong_mailbox"),
    }
)


def reason_refs(reason: str) -> dict[str, str]:
    """The audit refs of a reason. One that is not in the list gets no code, rather than stop the row."""
    code = reason.replace(":", "_")
    return {"reason": code, **({"reason_code": code} if code in SEND_REASONS else {})}
