"""Mask personal data before it reaches logs or audit payloads."""

from __future__ import annotations

import re
from typing import Any

_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# Phone: optional +, then 8-15 digits; up to three separators between digits, e.g. "+1 (415) 555-0134"
# or "415 - 555 - 0134".
# Separators include the Unicode dashes (U+2010-U+2015, e.g. "415–555–0134"), "/" and middle dots,
# which models and people both write.
_PHONE = re.compile(r"(?<![\w*])\+?\d(?:[\s().\-\u2010-\u2015\u2212/\u00b7\u2022]{0,3}\d){7,14}(?!\w)")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LONG_ID = re.compile(r"\b[A-Za-z]?\d{8,}\b")

# `mask` is super-linear on some inputs (the email and phone patterns rescan from every start), so
# free text is cut to a bounded length before it is masked for a log or an audit row (ADR 0007).
LOG_TEXT_MAX = 2000
# A cut must not leave half a phone number or ID that is too short to be masked: trailing digits,
# separators and a partial word at the cut are dropped too.
_TRAILING_FRAGMENT = re.compile(r"[\w@.+%\-]*[\d\s().\-\u2010-\u2015\u2212/\u00b7\u2022+]*$")


def _mask_phone(match: re.Match[str]) -> str:
    raw = match.group(0)
    if _ISO_DATE.fullmatch(raw):
        return raw  # a date, not a phone number
    digits = re.sub(r"\D", "", raw)
    return "*" * (len(digits) - 2) + digits[-2:]


def mask(text: str) -> str:
    """Return ``text`` with emails, phone numbers and long ID numbers masked."""
    if not text:
        return text
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    text = _PHONE.sub(_mask_phone, text)
    text = _LONG_ID.sub(lambda m: "*" * len(m.group(0)), text)
    return text


def truncate_for_log(text: str, limit: int = LOG_TEXT_MAX) -> str:
    """Cut ``text`` to at most ``limit`` characters plus a short marker, never inside a token.

    The partial token at the cut and any run of digits and separators before it are dropped, so
    "call 415 555 0134" cut after "415 555" does not leave six unmasked digits.
    """
    if len(text) <= limit:
        return text
    head = text[:limit]
    if not text[limit].isspace():
        head = _TRAILING_FRAGMENT.sub("", head)
    head = re.sub(r"[\d\s().\-\u2010-\u2015\u2212/\u00b7\u2022+]+$", "", head)
    return f"{head}…[+{len(text) - len(head)} chars]"


def mask_for_log(text: str, limit: int = LOG_TEXT_MAX) -> str:
    """Truncate (bounded time), then mask. Use for any free text headed for a log or audit row."""
    return mask(truncate_for_log(text, limit))


def mask_obj(value: Any, limit: int | None = None) -> Any:
    """Recursively mask every string (dict keys included) inside dicts, lists and tuples.

    With ``limit``, every string is first cut with `truncate_for_log`. Non-string scalars
    (numbers, bools, None) pass through unchanged.
    """
    if isinstance(value, str):
        return mask(value) if limit is None else mask_for_log(value, limit)
    if isinstance(value, dict):
        return {mask_obj(k, limit): mask_obj(v, limit) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [mask_obj(v, limit) for v in value]
    return value
