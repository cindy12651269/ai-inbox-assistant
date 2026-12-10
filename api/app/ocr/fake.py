"""Scripted OcrBackend for tests: no binary, no image work."""

from __future__ import annotations

from collections.abc import Callable

from app.domain.ocr import ModelCall, OcrPage, OcrResult, OcrWord, OnCall, ignore_call


def page(number: int, *lines: str, confidence: float = 0.97) -> OcrPage:
    """A page from plain text lines, every word with the same confidence."""
    return OcrPage(number, tuple(tuple(OcrWord(w, confidence) for w in line.split()) for line in lines))


class FakeOcrBackend:
    name = "fake"

    def __init__(
        self, *pages: OcrPage, error: Exception | None = None, calls: tuple[ModelCall, ...] = ()
    ) -> None:
        self.pages, self.error, self.calls = pages, error, calls
        self.reads: list[tuple[bytes, str]] = []
        # Called at the start of each read (tests check the session or start a rival run there).
        self.on_read: Callable[[], None] | None = None

    def read(self, content: bytes, content_type: str, on_call: OnCall = ignore_call) -> OcrResult:
        self.reads.append((content, content_type))
        if self.on_read is not None:
            self.on_read()
        for call in self.calls:
            on_call(call)
        if self.error is not None:
            raise self.error
        return OcrResult("fake 1", self.pages)
