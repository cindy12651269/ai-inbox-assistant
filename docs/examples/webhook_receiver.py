"""How a receiver checks a pushed extraction (ADR 0042). Standard library only; copy what you need.

Tested in api/tests/test_extraction_push.py. Any Standard Webhooks library does the same.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping

TOLERANCE_S = 5 * 60


class NotGenuine(Exception):
    """Answer 400 and do nothing with the request."""


def verify(headers: Mapping[str, str], body: bytes, secret: str, now: float | None = None) -> dict:
    """The event, if the request is genuine and recent. `headers` has lower-case names, and `body` is
    the raw request body: parsing it and writing it out again would break the signature."""
    try:
        event_id, timestamp = headers["webhook-id"], headers["webhook-timestamp"]
        signatures = headers["webhook-signature"].split()
        sent_at = int(timestamp)
    except (KeyError, ValueError):
        raise NotGenuine("a header is missing or malformed") from None
    if abs((time.time() if now is None else now) - sent_at) > TOLERANCE_S:
        raise NotGenuine("the request is too old, or a clock is wrong")
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{event_id}.{timestamp}.".encode() + body
    expected = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    # More than one signature is sent while a secret is being changed: any one may match.
    if not any(hmac.compare_digest(expected.encode(), s.encode()) for s in signatures):
        raise NotGenuine("the signature does not match")
    return json.loads(body)


def handle(headers: Mapping[str, str], body: bytes, secret: str, seen: set[str], now: float | None = None):
    """Return the event the first time, and None for a repeat. Answer 2xx to both.

    `seen` stands for a table of yours with a unique key: store the id in the same transaction as what
    you do with the event, and keep it. The same event can arrive again days later."""
    event = verify(headers, body, secret, now)
    if event["id"] in seen:
        return None
    seen.add(event["id"])
    return event
