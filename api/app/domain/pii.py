"""Mask personal data before it reaches logs or audit payloads."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from typing import Any

# Letters of any script count as part of an address, and none of them hides a number: text in
# Chinese or Japanese has no spaces around what it quotes.
_DELIMITERS = (
    r'\s@＠<>()\[\]",;:、。，；：（）'
    r"「」『』《》【】！？"
)
_LOCAL_CHAR = re.compile(rf"[^{_DELIMITERS}]")
_LABEL = rf"[^{_DELIMITERS}.．!?'*/\\|{{}}=%&#]"
_TLD = rf"[^{_DELIMITERS}.．!?'*/\\|{{}}=%&#\d_\-]"
_AT_SIGN = re.compile(r"[@＠]|%40")
_DOMAIN = re.compile(rf"(?:{_LABEL}+[.．。])+{_TLD}{{2,}}")
_FULL_STOPS = ("．", "。")
_MAX_LOCAL = 254  # longer than any real address, and it bounds the walk back from each "@"
_MAX_QUOTED = 66
# Ids that look partly like numbers: UUIDs, and hashes (24 or more hex characters). Both need
# letters, so that digits written in such a shape are still masked.
_PROTECTED = re.compile(
    r"(?<![0-9A-Za-z])("
    r"(?=[0-9\-]{0,35}[a-fA-F])"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(?=(?:[0-9]*[a-fA-F]){4})[0-9a-fA-F]{24,}"
    r")(?![0-9A-Za-z])"
)
# Separators include spaces, the Unicode dashes (e.g. "415–555–0134"), "/", middle dots, "_" and
# the full-width and Japanese forms that models and people write.
_DASHES = r"\-‐-―−ー－ｰ"
_SEP = rf"\s().{_DASHES}_/·•・･（）．／"
# One or two letters before a long number: a national or account id such as "A123456789".
_LETTER_ID = re.compile(r"(?<![0-9A-Za-z])[A-Za-z]{1,2}\d{7,}(?![0-9A-Za-z])")
# A number of 8 or more digits: optional +, then up to three separators between digits, e.g.
# "+1 (415) 555-0134". The whole run is matched, however long, so that no tail of it is left over.
# Words, "_" or "*" may touch it.
_PHONE = re.compile(rf"(?<!\d)[+＋]?\d(?:[{_SEP}]{{0,3}}\d){{7,}}")
# A local number without its area code, e.g. "555-0134" or "555.0134".
_LOCAL_PHONE = re.compile(
    rf"(?<!\d)(?<!\d[.\-])\d{{3}}(?:[^\S\n]?[.{_DASHES}][^\S\n]?|[^\S\n])\d{{4}}(?!\d)(?![.\-]\d)"
)
# A date standing on its own, inside or next to a number.
_ISO_DATE = re.compile(r"(?<![\d\-])(\d{4}-\d{2}-\d{2})(?![\d\-])")


# Characters that show nothing but are not category Cf: joiners, variation selectors, fillers.
_IGNORABLE = frozenset(
    chr(i)
    for first, last in (
        (0x034F, 0x034F),
        (0x115F, 0x1160),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x2065, 0x2065),
        (0x3164, 0x3164),
        (0xFE00, 0xFE0F),
        (0xFFA0, 0xFFA0),
        (0xFFF0, 0xFFF8),
        (0xE0000, 0xE0FFF),
    )
    for i in range(first, last + 1)
)


def _visible(match: re.Match[str]) -> str:
    """One token without its invisible characters. A space takes the place of one that kept a number
    apart from a word or `_`, because glued together `mask` misses the number. Never inside an
    address (only before a `_` in its domain): a space there would split it and hide it from `mask`."""
    token = match.group(0)
    kept = [(c, c in _IGNORABLE or unicodedata.category(c) == "Cf") for c in token]
    address = any(c in "@\uff20" for c, hidden in kept if not hidden)
    out: list[str] = []
    dropped = seen_at = False
    for c, hidden in kept:
        if hidden:
            dropped = True
            continue
        if dropped and out:
            a = out[-1]
            word_a, word_c = a.isalpha() or a == "_", c.isalpha() or c == "_"
            glued = (word_a and c.isdigit()) or (a.isdigit() and word_c)
            if (glued and not address) or (seen_at and c == "_"):
                out.append(" ")
        dropped = False
        seen_at = seen_at or c in "@\uff20"
        out.append(c)
    return "".join(out)


def drop_invisible(text: str) -> str:
    """Remove zero-width spaces, direction marks, soft hyphens and the like: one inside a number or
    an address hides it from `mask`."""
    return re.sub(r"\S+", _visible, text)


# `mask` is super-linear on some inputs (the email and phone patterns rescan from every start), so
# free text is cut to a bounded length before it is masked for a log or an audit row (ADR 0007).
LOG_TEXT_MAX = 2000


def _mask_phone(match: re.Match[str]) -> str:
    """Stars for every digit but the last two. Dates in the run are kept, so "2026-12-13 14" stays."""
    parts = _ISO_DATE.split(match.group(0))  # dates at the odd positions
    digits = [re.sub(r"\D", "", part) for part in parts[::2]]
    if len(parts) > 1 and sum(map(len, digits)) < 7:
        return match.group(0)
    last = max(i for i, d in enumerate(digits) if d)
    for i, found in enumerate(digits):
        if not found:
            continue
        part = parts[2 * i]
        core = part.strip()
        stars = "*" * (len(found) - 2) + found[-2:] if i == last else "*" * len(found)
        parts[2 * i] = part.replace(core, stars)
    return "".join(parts)


def _is_space(c: str) -> bool:
    return c.isspace() and c != "\n"


def _local_start(text: str, end: int, floor: int) -> int:
    """Where the local part that ends at `end` begins, never before `floor`."""
    if end > floor and text[end - 1] == '"':
        quote = text.rfind('"', max(floor, end - _MAX_QUOTED), end - 1)
        if quote >= 0:
            return quote
    start = end
    while start > max(floor, end - _MAX_LOCAL) and _LOCAL_CHAR.match(text[start - 1]):
        start -= 1
    return start


def _domain_at(text: str, start: int) -> str | None:
    found = _DOMAIN.match(text, start)
    if not found:
        return None
    domain = found.group(0)
    if _AT_SIGN.match(text, found.end()):
        # The match ran on into the next address: end it before that one's local part.
        stops = [i for i, c in enumerate(domain) if c in _FULL_STOPS]
        for cut in [*stops, domain.rfind(".")]:
            if cut > 0 and _DOMAIN.fullmatch(domain, 0, cut):
                return domain[:cut]
    return domain


def _addresses(text: str) -> Iterator[tuple[int, int, str]]:
    """(start, end, domain) of every address. The search starts from each "@" and walks back, so an
    address glued to the end of another one is found too."""
    done = 0
    for sign in _AT_SIGN.finditer(text):
        if sign.start() < done:
            continue
        after = sign.end()
        while after < min(len(text), sign.end() + 2) and _is_space(text[after]):
            after += 1
        # The domain first: without one there is no address, and no need to walk back.
        domain = _domain_at(text, after)
        if domain is None:
            continue
        end = sign.start()
        while end > max(done, sign.start() - 2) and _is_space(text[end - 1]):
            end -= 1
        start = _local_start(text, end, done)
        if start == end:
            continue
        done = after + len(domain)
        yield start, done, domain


def _mask_addresses(text: str) -> str:
    out: list[str] = []
    done = 0
    for start, end, domain in _addresses(text):
        first = "" if text[start] in '"*' else text[start]
        out += [text[done:start], f"{first}***@{domain}"]
        done = end
    out.append(text[done:])
    return "".join(out)


def mask(text: str) -> str:
    """Return ``text`` with emails, phone numbers and long ID numbers masked.

    Invisible characters are dropped first, because one inside a number hides it. Text that holds
    nothing to mask comes back unchanged, invisible characters included."""
    if not text:
        return text
    visible = text if text.isascii() else drop_invisible(text)
    masked = _mask_visible(visible)
    return text if masked == visible else masked


def _mask_visible(text: str) -> str:
    text = _mask_addresses(text)
    # `split` puts the protected ids at the odd positions.
    parts = _PROTECTED.split(text)
    parts[::2] = [_mask_numbers(part) for part in parts[::2]]
    return "".join(parts)


# Two years joined by a dash, as in "2025-2026" or "FY2025–2026": eight digits, but a school year or
# a budget period, not a phone number.
_YEAR_RANGE = re.compile(rf"(?<!\d)((?:19|20)\d\d)[{_DASHES}]((?:19|20)\d\d)(?!\d)")
_TOUCHING = re.compile(r"[\d+＋]")


def _is_year_range(text: str, match: re.Match[str]) -> bool:
    """A real range: the second year is the next one or a few later, and no digit, `+` or `(` stands
    next to it (through a space or a separator), which would make it part of a longer number."""
    first, last = int(match.group(1)), int(match.group(2))
    if not 0 < last - first <= 10:
        return False
    before = text[max(0, match.start() - 3) : match.start()].rstrip(" ()._/·")
    after = text[match.end() : match.end() + 3].lstrip(" ()._/·")
    if (before and (_TOUCHING.match(before[-1]) or before[-1] in _DASHES)) or (
        after and (after[0].isdigit() or after[0] in _DASHES)
    ):
        return False
    return True


def _mask_numbers(text: str) -> str:
    """Mask the numbers in `text`, leaving year ranges alone (and so not looking across them)."""
    out, done = [], 0
    for match in _YEAR_RANGE.finditer(text):
        if _is_year_range(text, match):
            out += [_mask_run(text[done : match.start()]), match.group(0)]
            done = match.end()
    out.append(_mask_run(text[done:]))
    return "".join(out)


def _mask_run(text: str) -> str:
    text = _LETTER_ID.sub(lambda m: "*" * len(m.group(0)), text)
    text = _PHONE.sub(_mask_phone, text)
    return _LOCAL_PHONE.sub(_mask_phone, text)


# What a number is written with, and what ends a word. Used to walk back from a cut.
_NUMBER_CHARS = re.compile(rf"[\d+＋{_SEP}]")
_WORD_CHARS = re.compile(rf"[@\uff20]|{_LOCAL_CHAR.pattern}")


def _back(text: str, end: int, chars: re.Pattern[str]) -> int:
    """Where the run of `chars` that ends at `end` begins. A loop, not an end-anchored regular
    expression, which a crafted text can stall for seconds."""
    while end and chars.match(text[end - 1]):
        end -= 1
    return end


def truncate_for_log(text: str, limit: int = LOG_TEXT_MAX) -> str:
    """Cut ``text`` to at most ``limit`` characters plus a short marker, never inside a token.

    The partial token at the cut and any run of digits and separators before it are dropped, so
    "call 415 555 0134" cut after "415 555" does not leave six unmasked digits.
    """
    if len(text) <= limit:
        return text
    end = limit
    if not text[limit].isspace():
        end = _back(text, _back(text, end, _NUMBER_CHARS), _WORD_CHARS)
    # An address may have spaces in it: if one lies across the cut, drop all of it.
    near = max(0, end - 2 * _MAX_LOCAL)
    for start, stop, _ in _addresses(text[near : limit + 2 * _MAX_LOCAL]):
        if near + start < end < near + stop:
            end = near + start
    end = _back(text, end, _NUMBER_CHARS)
    return f"{text[:end]}…[+{len(text) - end} chars]"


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
