"""OCR abstraction: a document's bytes in, its text out as pages of lines of words (ADR 0008).

Tesseract comes first (`app/ocr/tesseract.py`). Other backends implement the same protocol, so the
same field parser runs on each of them and an eval can compare them fairly.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


@dataclass(frozen=True)
class OcrWord:
    text: str
    confidence: float  # 0.0 - 1.0
    after_gap: bool = False  # far from the previous word on the line: maybe another column


@dataclass(frozen=True)
class OcrPage:
    number: int  # from 1
    lines: tuple[tuple[OcrWord, ...], ...]


@dataclass(frozen=True)
class OcrResult:
    engine: str  # name and version, stored with the extraction
    pages: tuple[OcrPage, ...]


class Unreadable(StrEnum):
    CORRUPT = "corrupt"
    ENCRYPTED = "encrypted"
    TOO_MANY_PAGES = "too_many_pages"
    IMAGE_TOO_LARGE = "image_too_large"
    TIMEOUT = "timeout"


class DocumentUnreadable(Exception):
    """This document cannot be read, and trying again will not help: a human must look at it."""

    def __init__(self, code: Unreadable):
        super().__init__(f"document unreadable: {code.value}")
        self.code = code


class OcrUnavailable(RuntimeError):
    """The backend itself is not usable (e.g. a missing program). No document is at fault."""


class OcrBackend(Protocol):
    name: str

    def read(self, content: bytes, content_type: str) -> OcrResult:
        """Read every page. Raise DocumentUnreadable or OcrUnavailable as described there."""
        ...
