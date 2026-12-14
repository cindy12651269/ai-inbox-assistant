"""Rules of the public demo (ADR 0015): who a visitor is, and when a new email is refused. Pure."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from dataclasses import dataclass
from enum import StrEnum

MIN_SECRET_CHARS = 32
CALLS_PER_EMAIL = 3  # classify, urgency and draft: the most one email asks of the model


class Refusal(StrEnum):
    VISITOR = "visitor"  # this visitor sent too many in the last hour
    DAILY = "daily"  # the demo used up its day
    BUSY = "busy"  # too many tokens in the last minute


@dataclass(frozen=True)
class Limits:
    daily_emails: int
    visitor_hourly_emails: int
    daily_tokens: int
    minute_tokens: int
    reserve_tokens: int  # set aside for one email before its real usage is known
    daily_requests: int  # model calls a day; each email is counted as CALLS_PER_EMAIL


@dataclass(frozen=True)
class Usage:
    day_emails: int
    day_tokens: int
    minute_tokens: int
    visitor_hour_emails: int


def refusal(usage: Usage, limits: Limits) -> Refusal | None:
    """Why one more email is refused now, or None."""
    if (
        usage.day_emails >= limits.daily_emails
        or usage.day_tokens + limits.reserve_tokens > limits.daily_tokens
        or (usage.day_emails + 1) * CALLS_PER_EMAIL > limits.daily_requests
    ):
        return Refusal.DAILY
    if usage.visitor_hour_emails >= limits.visitor_hourly_emails:
        return Refusal.VISITOR
    if usage.minute_tokens + limits.reserve_tokens > limits.minute_tokens:
        return Refusal.BUSY
    return None


def _digest(secret: str, purpose: str, value: str) -> str:
    return hmac.new(secret.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def sign_visitor(secret: str, org_id: str) -> str:
    """The cookie value: the visitor's org id and its signature."""
    return f"{org_id}.{_digest(secret, 'cookie', org_id)}"


def read_visitor(secret: str, cookie: str) -> str | None:
    """The org id of a cookie signed with `secret`, or None."""
    org_id, _, signature = cookie.partition(".")
    expected = _digest(secret, "cookie", org_id)
    return org_id if hmac.compare_digest(signature.encode(), expected.encode()) else None


def hash_address(secret: str, ip: str) -> str:
    """A keyed hash of an IP address: the address itself is never stored. An IPv6 address counts
    as its /64, because one visitor has a whole one to choose from."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return _digest(secret, "ip", ip)
    if address.version == 6 and address.ipv4_mapped is None:
        ip = str(ipaddress.ip_network(f"{address}/64", strict=False))
    return _digest(secret, "ip", ip)
