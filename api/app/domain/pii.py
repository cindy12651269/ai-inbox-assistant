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


def mask_obj(value: Any) -> Any:
    """Recursively mask every string (dict keys included) inside dicts, lists and tuples.

    Non-string scalars (numbers, bools, None) pass through unchanged.
    """
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {mask_obj(k): mask_obj(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [mask_obj(v) for v in value]
    return value
