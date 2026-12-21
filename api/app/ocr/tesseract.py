"""Tesseract backend: poppler renders PDF pages, Tesseract reads them.

Needs the `tesseract` and `pdftoppm` programs (macOS: `brew install tesseract poppler`; the Docker
image has both). pytesseract is imported lazily. OCR time per page is bounded.
"""

from __future__ import annotations

from itertools import groupby
from typing import Any

from app.domain.ocr import (
    DocumentUnreadable,
    OcrPage,
    OcrResult,
    OcrUnavailable,
    OcrWord,
    OnCall,
    Unreadable,
    ignore_call,
)
from app.ocr.images import page_images

LONGEST_SIDE_PX = 2400  # about 200 dpi for A4, whatever page size the PDF claims
OCR_TIMEOUT_S = 60
# Page segmentation mode (ADR 0021). 4 = a single column of variable-size text: it reads the large
# title line that 6 (one uniform block) drops. Set with TESSERACT_PSM.
DEFAULT_PSM = 4
# A gap wider than this many word heights may separate two columns.
COLUMN_GAP = 2.0
_INSTALL = "install tesseract and poppler (macOS: brew install tesseract poppler)"


class TesseractBackend:
    name = "tesseract"

    def __init__(self, lang: str = "eng", psm: int = DEFAULT_PSM) -> None:
        self._lang = lang
        self._config = f"--psm {psm}"

    def read(self, content: bytes, content_type: str, on_call: OnCall = ignore_call) -> OcrResult:
        import pytesseract

        try:
            version = pytesseract.get_tesseract_version()
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailable(_INSTALL) from exc
        images = page_images(content, content_type, LONGEST_SIDE_PX)
        pages = tuple(OcrPage(n, self._lines(image)) for n, image in enumerate(images, start=1))
        return OcrResult(f"tesseract {version}", pages)

    def _lines(self, image: Any) -> tuple[tuple[OcrWord, ...], ...]:
        import pytesseract

        try:
            data = pytesseract.image_to_data(
                image,
                lang=self._lang,
                config=self._config,
                timeout=OCR_TIMEOUT_S,
                output_type=pytesseract.Output.DICT,
            )
        except pytesseract.TesseractError as exc:  # a RuntimeError too, so it must come first
            if "language" in str(exc).lower():
                raise OcrUnavailable(f"tesseract has no {self._lang!r} language data") from exc
            raise
        except RuntimeError as exc:
            if "timeout" in str(exc).lower():
                raise DocumentUnreadable(Unreadable.TIMEOUT) from exc
            raise
        keys = ("block_num", "par_num", "line_num", "text", "conf", "left", "width", "height")
        rows = zip(*(data[k] for k in keys), strict=True)
        lines = []
        for _key, group in groupby(rows, key=lambda r: r[:3]):
            words: list[OcrWord] = []
            previous_end = None
            for *_ids, text, conf, left, width, height in group:
                if not text.strip() or float(conf) < 0:
                    continue
                gap = previous_end is not None and left - previous_end > COLUMN_GAP * height
                words.append(OcrWord(text.strip(), min(float(conf) / 100, 1.0), gap))
                previous_end = left + width
            if words:
                lines.append(tuple(words))
        return tuple(lines)
