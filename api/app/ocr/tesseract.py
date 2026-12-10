"""Tesseract backend: poppler renders PDF pages, Tesseract reads them.

Needs the `tesseract` and `pdftoppm` programs (macOS: `brew install tesseract poppler`; the Docker
image has both). The Python libraries are imported lazily. Files come from strangers, so pages,
pixels and time are all bounded.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from itertools import groupby
from typing import Any

from app.domain.documents import PDF
from app.domain.ocr import DocumentUnreadable, OcrPage, OcrResult, OcrUnavailable, OcrWord, Unreadable

MAX_PAGES = 10
LONGEST_SIDE_PX = 2400  # about 200 dpi for A4, whatever page size the PDF claims
MAX_IMAGE_PIXELS = 40_000_000
PDF_TIMEOUT_S = 30
OCR_TIMEOUT_S = 60
# 6 = one uniform block of text: keeps a label and its value on one line.
_CONFIG = "--psm 6"
# A gap wider than this many word heights may separate two columns.
COLUMN_GAP = 2.0
_INSTALL = "install tesseract and poppler (macOS: brew install tesseract poppler)"


class TesseractBackend:
    name = "tesseract"

    def __init__(self, lang: str = "eng") -> None:
        self._lang = lang

    def read(self, content: bytes, content_type: str) -> OcrResult:
        import pytesseract

        try:
            version = pytesseract.get_tesseract_version()
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailable(_INSTALL) from exc
        images = _pdf_pages(content) if content_type == PDF else iter([_image(content)])
        pages = tuple(OcrPage(n, self._lines(image)) for n, image in enumerate(images, start=1))
        return OcrResult(f"tesseract {version}", pages)

    def _lines(self, image: Any) -> tuple[tuple[OcrWord, ...], ...]:
        import pytesseract

        try:
            data = pytesseract.image_to_data(
                image,
                lang=self._lang,
                config=_CONFIG,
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


def _pdf_pages(content: bytes) -> Iterator[Any]:
    """Render one page at a time, so only one page image is in memory."""
    from pdf2image import convert_from_bytes, pdfinfo_from_bytes
    from pdf2image import exceptions as errors

    try:
        count = int(pdfinfo_from_bytes(content, timeout=PDF_TIMEOUT_S)["Pages"])
        if count > MAX_PAGES:
            raise DocumentUnreadable(Unreadable.TOO_MANY_PAGES)
        if count < 1:
            raise DocumentUnreadable(Unreadable.CORRUPT)
        for n in range(1, count + 1):
            images = convert_from_bytes(
                content,
                first_page=n,
                last_page=n,
                size=LONGEST_SIDE_PX,
                grayscale=True,
                timeout=PDF_TIMEOUT_S,
            )
            if not images:
                raise DocumentUnreadable(Unreadable.CORRUPT)
            yield images[0]
    except errors.PDFInfoNotInstalledError as exc:
        raise OcrUnavailable(_INSTALL) from exc
    except errors.PDFPopplerTimeoutError as exc:
        raise DocumentUnreadable(Unreadable.TIMEOUT) from exc
    except (errors.PDFPageCountError, errors.PDFSyntaxError) as exc:
        encrypted = "password" in str(exc).lower()
        raise DocumentUnreadable(Unreadable.ENCRYPTED if encrypted else Unreadable.CORRUPT) from exc


def _image(content: bytes) -> Any:
    from PIL import Image, ImageOps

    try:
        image = Image.open(io.BytesIO(content), formats=["PNG", "JPEG"])  # reads the header only
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise DocumentUnreadable(Unreadable.IMAGE_TOO_LARGE)
        image = ImageOps.exif_transpose(image).convert("L")
    except DocumentUnreadable:
        raise
    except Image.DecompressionBombError as exc:
        raise DocumentUnreadable(Unreadable.IMAGE_TOO_LARGE) from exc
    except Exception as exc:
        # Decoding depends on the bytes alone, so any error (OSError, struct.error, ...) is the
        # file's fault and would happen again on every run.
        raise DocumentUnreadable(Unreadable.CORRUPT) from exc
    image.thumbnail((LONGEST_SIDE_PX, LONGEST_SIDE_PX))
    return image
