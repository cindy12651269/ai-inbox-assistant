"""Scripted OcrBackend for tests: no binary, no image work."""

from __future__ import annotations

from collections.abc import Callable

from app.domain.ocr import OcrPage, OcrResult, OcrWord


def page(number: int, *lines: str, confidence: float = 0.97) -> OcrPage:
    """A page from plain text lines, every word with the same confidence."""
    return OcrPage(number, tuple(tuple(OcrWord(w, confidence) for w in line.split()) for line in lines))


class FakeOcrBackend:
    name = "fake"

    def __init__(self, *pages: OcrPage, error: Exception | None = None) -> None:
        self.pages, self.error = pages, error
        self.reads: list[tuple[bytes, str]] = []
        # Called at the start of each read (tests check the session or start a rival run there).
        self.on_read: Callable[[], None] | None = None

    def read(self, content: bytes, content_type: str) -> OcrResult:
        self.reads.append((content, content_type))
        if self.on_read is not None:
            self.on_read()
        if self.error is not None:
            raise self.error
        return OcrResult("fake 1", self.pages)
