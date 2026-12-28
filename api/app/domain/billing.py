"""Plans and the monthly message cap (task 2.3, ADR 0027). Pure.

One message counts once, when it is first taken for processing, in the UTC calendar month of that
moment. A retry counts nothing more, and a failed run stays counted: the model was called.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

FREE_CAP = 50
PRO_CAP = 1000
# Stripe subscription statuses that are Pro. `past_due`: Stripe is still retrying the payment.
PRO_STATUSES = frozenset({"active", "trialing", "past_due"})
# A subscription in one of these still exists at Stripe: a second Checkout would make another.
NEEDS_PORTAL = frozenset({"incomplete", "unpaid", "paused"})
ENDED_STATUSES = frozenset({"canceled", "incomplete_expired"})


def is_pro(status: str | None) -> bool:
    return status in PRO_STATUSES


def has_ended(status: str | None) -> bool:
    return status in ENDED_STATUSES


def can_checkout(status: str | None) -> bool:
    """Whether a new Checkout may be started for an org whose subscription has this status."""
    return not is_pro(status) and status not in NEEDS_PORTAL


def _digest(*parts: str | None) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


# Stripe replays its first answer to a repeated idempotency key for 24 hours, so a key holds all
# that may differ between two requests. `created_at` tells apart two orgs that had the same id.


def customer_key(org_id: str, created_at: datetime) -> str:
    return f"customer:{org_id}:{_digest(created_at.astimezone(UTC).isoformat())}"


def checkout_key(
    org_id: str, created_at: datetime, previous: str | None, price_id: str, base_url: str
) -> str:
    """`previous` is the Checkout Session stored before this one, if any."""
    created = created_at.astimezone(UTC).isoformat()
    return f"checkout:{org_id}:{_digest(created, previous, price_id, base_url)}"


def cap_for(status: str | None) -> int:
    """Messages a month for an org whose subscription has this status; None is no subscription."""
    return PRO_CAP if is_pro(status) else FREE_CAP


def period_of(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m")


def has_room(used: int, cap: int) -> bool:
    return used < cap
