"""Rules for the knowledge base: which files are accepted and how they become chunks, and how a query
is prepared and two rankings are merged (ADR 0014). Pure.

The text is masked here, before anything else sees it: what is stored, embedded, indexed and later
cited is the masked text only.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Hashable, Sequence

from app.domain.pii import LOG_TEXT_MAX, drop_invisible, mask

MAX_KB_FILE_BYTES = 200_000
MAX_KB_DOCUMENTS = 50  # per org, for uploads through the review API
# `mask` is super-linear on some inputs, so it only ever sees one bounded paragraph (ADR 0007).
MAX_PARAGRAPH_CHARS = LOG_TEXT_MAX
MAX_CHUNK_CHARS = 1200
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,119}")
_SUFFIXES = (".md", ".txt")
_BLANK_LINES = re.compile(r"\n[ \t]*\n\s*")
# `mask` only sees a number that stands alone, not one glued to letters or `_` as in file names.
_NAME_JOINTS = re.compile(r"_|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


class InvalidDocument(ValueError):
    """The file cannot be used. The message never quotes its name or content."""


# A date written with `_` or `.` between its parts, as in "notes_2026_12_13.md": a calendar date, so
# it is read as one (with dashes) before the name is checked for numbers.
_UNDERSCORE_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[_.](0[1-9]|1[0-2])[_.](0[1-9]|[12]\d|3[01])(?!\d)")


def check_source(source: str) -> str:
    """The file name a document is known by. It is stored and cited, so it must carry no PII."""
    if not _SOURCE.fullmatch(source) or not source.lower().endswith(_SUFFIXES):
        raise InvalidDocument("the file name must be a plain .md or .txt name, up to 120 characters")
    dated = _UNDERSCORE_DATE.sub(r"\1-\2-\3", source)
    spaced = _NAME_JOINTS.sub(" ", dated)
    if mask(dated) != dated or mask(spaced) != spaced:
        raise InvalidDocument("the file name looks like it holds personal data; rename the file")
    return source


def has_room(documents: int, *, replacing: bool, limit: int = MAX_KB_DOCUMENTS) -> bool:
    """Whether an org with this many documents may store one more. Replacing adds none."""
    return replacing or documents < limit


def _split(text: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters, cut at whitespace where there is any."""
    pieces = []
    while len(text) > limit:
        cut = max(text.rfind(" ", 0, limit + 1), text.rfind("\n", 0, limit + 1))
        cut = cut if cut > 0 else limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*pieces, text]


_YEAR = re.compile(r"\s*(?:19|20)\d\d[.\s]*")
_NUMBER_PUNCTUATION = " ()+-./"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _mask_split_numbers(paragraphs: list[str]) -> list[str]:
    """Mask a number written with a blank line in its middle, which `mask` on each paragraph
    cannot see."""
    for i in range(len(paragraphs) - 1):
        first, second = paragraphs[i], paragraphs[i + 1]
        start = len(first)
        while start and (first[start - 1].isdigit() or first[start - 1] in _NUMBER_PUNCTUATION):
            start -= 1
        end = 0
        while end < len(second) and (second[end].isdigit() or second[end] in _NUMBER_PUNCTUATION):
            end += 1
        # A date is not half of a number: only what is after the last one, or before the first, counts.
        tail, head = _DATE.split(first[start:])[-1], _DATE.split(second[:end])[0]
        start, end = len(first) - len(tail), len(head)
        if not any(c.isdigit() for c in tail) or not any(c.isdigit() for c in head):
            continue
        joined = f"{tail}\n\n{head}"
        # "since 2019" above a paragraph that opens with "2020" is two years, not a number.
        if (_YEAR.fullmatch(tail) and _YEAR.fullmatch(head)) or mask(joined) == joined:
            continue
        paragraphs[i] = first[:start] + re.sub(r"\d", "*", tail)
        paragraphs[i + 1] = re.sub(r"\d", "*", head) + second[end:]
    return paragraphs


def prepare_chunks(content: bytes) -> list[str]:
    """Masked chunks of one file, in order. Paragraphs are packed up to MAX_CHUNK_CHARS.

    Each paragraph is masked whole and only then split, so a split cannot leave half a phone number.
    """
    if len(content) > MAX_KB_FILE_BYTES:
        raise InvalidDocument(f"the file is larger than {MAX_KB_FILE_BYTES} bytes")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidDocument("the file is not UTF-8 text") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Control characters only (Postgres cannot store a NUL). Odd spaces become plain ones.
    if any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text):
        raise InvalidDocument("the file holds control characters")
    text = _plain_spaces(text)

    chunks: list[str] = []
    paragraphs = [p for p in (p.strip() for p in _BLANK_LINES.split(text)) if p]
    for paragraph in _mask_split_numbers(paragraphs):
        if len(paragraph) > MAX_PARAGRAPH_CHARS:
            raise InvalidDocument(
                f"a paragraph is longer than {MAX_PARAGRAPH_CHARS} characters; add blank lines"
            )
        for piece in _split(mask(paragraph), MAX_CHUNK_CHARS):
            if chunks and len(chunks[-1]) + 2 + len(piece) <= MAX_CHUNK_CHARS:
                # Not masked again: across a blank line `mask` reads a date and a list number as
                # one phone number.
                chunks[-1] = f"{chunks[-1]}\n\n{piece}"
            else:
                chunks.append(piece)
    if not chunks:
        raise InvalidDocument("the file has no text")
    return chunks


def content_hash(chunks: list[str]) -> str:
    """Over the masked chunks, so no hash of unmasked text is kept."""
    return hashlib.sha256("\x00".join(chunks).encode()).hexdigest()


MAX_QUERY_CHARS = 2000
MAX_SEARCH_TERMS = 100
RRF_K = 60  # the usual constant: how much the first ranks outweigh the rest


def _plain_spaces(text: str) -> str:
    return drop_invisible("".join(" " if unicodedata.category(c) == "Zs" else c for c in text))


def prepare_query(text: str) -> str:
    """The search text of an email: masked like the documents, then cut to a bounded length.

    Masking comes first, so a cut can never leave part of a number or an address for `mask` to
    miss. Only a window of the email is masked; the end of a shortened window is thrown away,
    because the window itself may have split something there."""
    text = "".join(c if c in "\n\t" or unicodedata.category(c) != "Cc" else " " for c in text)
    text = _plain_spaces(text)
    window = text[: 2 * MAX_QUERY_CHARS]
    masked = mask(window)
    end = MAX_QUERY_CHARS
    if len(window) < len(text):
        end = min(end, max(len(masked) - _LONGEST_PII, 0))
    return masked[:end]


# Longer than any email address or phone number.
_LONGEST_PII = 320


# What `mask` leaves behind. A lone `*` or `**` is just emphasis in an email.
_MASKED = re.compile(r"\*\*\*@|\*{6,}")


# Postgres' `english` configuration drops these words from a query anyway. Counting them toward the
# cap would push words late in a long email out of the search (#79).
_STOPWORDS = frozenset(
    "a about above after again against all am an and any are as at be because been before being below "
    "between both but by can could did do does doing down during each few for from further had has have "
    "having he her here hers herself him himself his how i if in into is it its itself just me more most "
    "my myself no nor not now of off on once only or other our ours ourselves out over own same she "
    "should so some such than that the their theirs them themselves then there these they this those "
    "through to too under until up very was we were what when where which while who whom why will with "
    "would you your yours yourself yourselves".split()
)


def search_terms(query: str) -> list[str]:
    """The distinct words of a prepared query, for an OR full-text search. Masked tokens are left
    out: what is left of an address or a number says nothing about the subject. So are stopwords,
    before the cap, so that they never use up one of the MAX_SEARCH_TERMS."""
    words = (w for t in query.split() if not _MASKED.search(t) for w in re.findall(r"[^\W_]+", t))
    lowered = dict.fromkeys(w.lower() for w in words)
    return [w for w in lowered if w not in _STOPWORDS][:MAX_SEARCH_TERMS]


def fuse[T: Hashable](*rankings: Sequence[T]) -> list[T]:
    """Reciprocal rank fusion: each ranking adds 1 / (RRF_K + rank). Ties keep the order in which
    the items first appear, so the result is deterministic."""
    scores: dict[T, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda item: -scores[item])
