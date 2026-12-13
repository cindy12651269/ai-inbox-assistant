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

from app.domain.pii import LOG_TEXT_MAX, mask

MAX_KB_FILE_BYTES = 200_000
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


def check_source(source: str) -> str:
    """The file name a document is known by. It is stored and cited, so it must carry no PII."""
    if not _SOURCE.fullmatch(source) or not source.lower().endswith(_SUFFIXES):
        raise InvalidDocument("the file name must be a plain .md or .txt name, up to 120 characters")
    spaced = _NAME_JOINTS.sub(" ", source)
    if mask(source) != source or mask(spaced) != spaced:
        raise InvalidDocument("the file name looks like it holds personal data; rename the file")
    return source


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
    address = any(c == "@" for c, hidden in kept if not hidden)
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
        seen_at = seen_at or c == "@"
        out.append(c)
    return "".join(out)


def _drop_invisible(text: str) -> str:
    """Remove zero-width spaces, direction marks, soft hyphens and the like: one inside a number or
    an address hides it from `mask`."""
    return re.sub(r"\S+", _visible, text)


def _split(text: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters, cut at whitespace where there is any."""
    pieces = []
    while len(text) > limit:
        cut = max(text.rfind(" ", 0, limit + 1), text.rfind("\n", 0, limit + 1))
        cut = cut if cut > 0 else limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*pieces, text]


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
    for paragraph in filter(None, (p.strip() for p in _BLANK_LINES.split(text))):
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
    return _drop_invisible("".join(" " if unicodedata.category(c) == "Zs" else c for c in text))


def prepare_query(text: str) -> str:
    """The search text of an email: cut to a bounded length, then masked like the documents."""
    text = "".join(c if c in "\n\t" or unicodedata.category(c) != "Cc" else " " for c in text)
    text = _plain_spaces(text)
    if len(text) > MAX_QUERY_CHARS:
        text = _cut(text, MAX_QUERY_CHARS)
    return mask(text)


def _cut(text: str, limit: int) -> str:
    """At most `limit` characters, never ending in part of a number: the partial word at the cut
    and the words without a letter before it are dropped. Linear, unlike a regular expression that
    looks back from the end, which a crafted email can stall."""
    head = text[: limit + 1]
    space = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
    words = head[: space if space >= 0 else limit].split()
    while words and not any(c.isalpha() for c in words[-1]):
        words.pop()
    # A number can also be joined to the last word, as in "Tel:415".
    return " ".join(words).rstrip("0123456789+-.()/ ")


# What `mask` leaves behind. A lone `*` or `**` is just emphasis in an email.
_MASKED = re.compile(r"\*\*\*@|\*{6,}")


def search_terms(query: str) -> list[str]:
    """The distinct words of a prepared query, for an OR full-text search. Masked tokens are left
    out: what is left of an address or a number says nothing about the subject."""
    words = (w for t in query.split() if not _MASKED.search(t) for w in re.findall(r"[^\W_]+", t))
    return list(dict.fromkeys(w.lower() for w in words))[:MAX_SEARCH_TERMS]


def fuse[T: Hashable](*rankings: Sequence[T]) -> list[T]:
    """Reciprocal rank fusion: each ranking adds 1 / (RRF_K + rank). Ties keep the order in which
    the items first appear, so the result is deterministic."""
    scores: dict[T, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            scores[item] = scores.get(item, 0.0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda item: -scores[item])
