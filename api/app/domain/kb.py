"""Rules for knowledge-base files: which are accepted, and how they become chunks (ADR 0014). Pure.

The text is masked here, before anything else sees it: what is stored, embedded, indexed and later
cited is the masked text only.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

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


def _drop_invisible(text: str) -> str:
    """Remove every format character (Unicode Cf: zero-width spaces, direction marks, soft hyphens),
    because one inside a number or an address hides it from `mask`. Where removing it would glue a
    number to a word, which hides it too, a space takes its place."""
    out: list[str] = []
    dropped = False
    for c in text:
        if unicodedata.category(c) == "Cf":
            dropped = True
            continue
        if dropped and out:
            a = out[-1]
            if (a.isalpha() and c.isdigit()) or (a.isdigit() and c.isalpha()):
                out.append(" ")
        dropped = False
        out.append(c)
    return "".join(out)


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
    text = _drop_invisible("".join(" " if unicodedata.category(c) == "Zs" else c for c in text))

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
