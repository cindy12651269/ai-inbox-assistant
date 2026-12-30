"""The web form webhook (task 2.7, ADR 0032). Pure.

The signature is the gateway's scheme (ADR 0031): HMAC-SHA256, hex, of `<timestamp>.<raw body>`.
Both are tested against `testdata/form-signature-vectors.json`, so they cannot drift apart.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from datetime import timedelta

TOLERANCE_S = 300  # either way
MAX_BODY_BYTES = 64_000
MAX_EMAIL = 254
MAX_SUBJECT = 200
MAX_MESSAGE = 10_000
# The same sender and text within this is one submission sent twice.
SAME_CONTENT_WINDOW = timedelta(minutes=10)
LIMIT_WINDOW = timedelta(hours=1)
PER_SENDER = 5
PER_ORG = 60
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
# One plain address: no spaces, list separators, angle brackets or control characters.
_PART = r'[^@\s,;<>"\x00-\x1f\x7f]+'
EMAIL_PATTERN = rf"^{_PART}@{_PART}\.{_PART}$"
_TIMESTAMP = re.compile(r"[0-9]{10}")


def signed(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verified(secret: str, *, timestamp: str, signature: str, body: bytes, now_s: int) -> bool:
    if not _TIMESTAMP.fullmatch(timestamp):
        return False
    expected = signed(secret, timestamp, body)
    if not hmac.compare_digest(expected.encode(), signature.encode("utf-8", "replace")):
        return False
    return abs(now_s - int(timestamp)) <= TOLERANCE_S


def same_text(value: str) -> str:
    """What two submissions are compared by: Unicode NFC, runs of whitespace as one space. Case
    is kept."""
    return " ".join(unicodedata.normalize("NFC", value).split())
