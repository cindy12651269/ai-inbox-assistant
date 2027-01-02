"""Pushing a validated extraction to the customer's webhook (task 2.10, ADR 0042). Pure.

The headers and the signature follow the Standard Webhooks specification
(https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from app.domain.extraction import FIELD_NAMES, ExtractionStatus

EVENT_TYPE = "extraction.validated"
# A tuple, in the order of the CHECK in migration 0020.
PUSHED = (ExtractionStatus.VALIDATED, ExtractionStatus.APPROVED, ExtractionStatus.CORRECTED)

TOTAL_TIMEOUT_S = 10.0  # for one attempt, from the name lookup to the answer's headers
# A claim this old was left by a crash. Far longer than an attempt can take.
LEASE = timedelta(minutes=2)
# The pause after each failed attempt: 7 attempts in about 24 hours.
RETRY_AFTER = (
    timedelta(seconds=30),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=15),
)
MAX_ATTEMPTS = len(RETRY_AFTER) + 1

SECRET_PREFIX = "whsec_"
MIN_KEY_BYTES, MAX_KEY_BYTES = 24, 64  # the specification's limits
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class DeliveryState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"  # claimed by a worker
    DELIVERED = "delivered"
    FAILED = "failed"  # no attempt is left; an owner may send it again
    CANCELLED = "cancelled"  # the extraction changed before it was sent


class PushError(StrEnum):
    """Why an attempt got no HTTP status. The only words about an error that are stored or logged."""

    TIMEOUT = "timeout"
    CONNECT_FAILED = "connect_failed"  # no such host, refused, or a bad certificate
    NETWORK_ERROR = "network_error"
    UNEXPECTED = "unexpected"
    WORKER_STOPPED = "worker_stopped"  # the claim ran out: the event may have arrived


@dataclass(frozen=True)
class PushResult:
    """What one attempt gave: an HTTP status or an error, never both."""

    http_status: int | None = None
    error: PushError | None = None

    @property
    def delivered(self) -> bool:
        return self.http_status is not None and 200 <= self.http_status <= 299


def is_pushed(status: str) -> bool:
    return status in PUSHED


def retry_at(attempts: int, now: datetime) -> datetime | None:
    """When to try again after `attempts` failed ones, or None: that was the last."""
    return now + RETRY_AFTER[attempts - 1] if attempts < MAX_ATTEMPTS else None


def event_body(
    *,
    event_id: uuid.UUID,
    extraction_id: uuid.UUID,
    version: int,
    status: str,
    doc_type: str,
    fields: Iterable[Mapping[str, Any]],
) -> bytes:
    """The request body. Values stay as they are stored: strings, or null for a field not found."""
    if not is_pushed(status):
        raise ValueError("only a validated, approved or corrected extraction may be pushed")
    values = {f["name"]: f["value"] for f in fields}
    event = {
        "type": EVENT_TYPE,
        "id": str(event_id),
        "data": {
            "extraction_id": str(extraction_id),
            "version": version,
            "status": str(status),
            "document_type": doc_type,
            "fields": {name: values.get(name) for name in FIELD_NAMES},
        },
    }
    return json.dumps(event, separators=(",", ":")).encode()


def signing_key(secret: str) -> bytes:
    """The key in `whsec_<base64>`. ValueError never quotes the secret."""
    try:
        key = base64.b64decode(secret.removeprefix(SECRET_PREFIX), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if not secret.startswith(SECRET_PREFIX) or not MIN_KEY_BYTES <= len(key) <= MAX_KEY_BYTES:
        raise ValueError(
            f"must be {SECRET_PREFIX} and the base64 of {MIN_KEY_BYTES} to {MAX_KEY_BYTES} random bytes"
        )
    return key


def signed_headers(key: bytes, event_id: str, timestamp: int, body: bytes) -> dict[str, str]:
    signed = f"{event_id}.{timestamp}.".encode() + body
    signature = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": event_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": f"v1,{signature}",
    }


def webhook_host(url: str, *, production: bool) -> str:
    """The host of an allowed address: the only part of it that may be shown. ValueError, which never
    quotes the address, for any other."""
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        raise ValueError("is not a valid URL") from None
    if not host or not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        raise ValueError("is not a valid URL")
    if "@" in parts.netloc:
        raise ValueError("must not hold a user name or password")
    if parts.fragment:
        raise ValueError("must not have a fragment")
    local = parts.scheme == "http" and host in LOCAL_HOSTS and not production
    if parts.scheme != "https" and not local:
        raise ValueError("must be https:// (http:// only for localhost, and not in production)")
    return host
