"""OCR abstraction: a document's bytes in, its text out as pages of lines of words (ADR 0008).

Backends: Tesseract (`app/ocr/tesseract.py`) and a vision LLM (`app/ocr/vision.py`). The same field
parser runs on each of them, so the eval compares them fairly.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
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
    # The backend doubts a line. The parser sees confidence only inside the values it finds, so a
    # doubtful title, or a label it could not match, would go unnoticed without this.
    doubtful: bool = False


class Unreadable(StrEnum):
    CORRUPT = "corrupt"
    ENCRYPTED = "encrypted"
    TOO_MANY_PAGES = "too_many_pages"
    IMAGE_TOO_LARGE = "image_too_large"
    TIMEOUT = "timeout"
    INVALID_MODEL_OUTPUT = "invalid_model_output"  # the vision model's reply failed validation


class DocumentUnreadable(Exception):
    """This document cannot be read, and trying again will not help: a human must look at it."""

    def __init__(self, code: Unreadable):
        super().__init__(f"document unreadable: {code.value}")
        self.code = code


class OcrUnavailable(RuntimeError):
    """The backend itself is not usable (e.g. a missing program). No document is at fault."""


@dataclass(frozen=True)
class ModelCall:
    """One model call, for the audit trail and the eval. It never carries any text of the document."""

    model: str
    page: int  # from 1
    latency_ms: int
    valid: bool
    # None when the provider did not report them: unknown is never a made-up zero.
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    error: str | None = (
        None  # a type or reason code; for an HTTP error also the status and 200 masked characters
    )
    provider: str | None = None  # None for a backend that is not an LLM provider

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens


OnCall = Callable[[ModelCall], None]


def ignore_call(call: ModelCall) -> None:
    """Default `on_call`."""


class OcrBackend(Protocol):
    name: str

    def read(self, content: bytes, content_type: str, on_call: OnCall = ignore_call) -> OcrResult:
        """Read every page. Raise DocumentUnreadable or OcrUnavailable as described there.

        `on_call` gets every model call as soon as it ends, failed ones too, so that a call that was
        billed is recorded even when a later page raises.
        """
        ...
