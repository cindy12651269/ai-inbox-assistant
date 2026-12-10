"""Turn a stored file into page images, for every OCR backend.

Files come from strangers, so pages, pixels and time are all bounded. PDFs need poppler (`pdftoppm`).
The Python libraries are imported lazily.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import Any

from app.domain.documents import PDF
from app.domain.ocr import DocumentUnreadable, OcrUnavailable, Unreadable

MAX_PAGES = 10
MAX_IMAGE_PIXELS = 40_000_000
PDF_TIMEOUT_S = 30
INSTALL_POPPLER = "install poppler (macOS: brew install poppler)"


def page_images(content: bytes, content_type: str, longest_side: int) -> Iterator[Any]:
    """Grey page images, at most `longest_side` pixels on the longest side."""
    return _pdf_pages(content, longest_side) if content_type == PDF else iter([_image(content, longest_side)])


def _pdf_pages(content: bytes, longest_side: int) -> Iterator[Any]:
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
                size=longest_side,
                grayscale=True,
                timeout=PDF_TIMEOUT_S,
            )
            if not images:
                raise DocumentUnreadable(Unreadable.CORRUPT)
            yield images[0]
    except errors.PDFInfoNotInstalledError as exc:
        raise OcrUnavailable(INSTALL_POPPLER) from exc
    except errors.PDFPopplerTimeoutError as exc:
        raise DocumentUnreadable(Unreadable.TIMEOUT) from exc
    except (errors.PDFPageCountError, errors.PDFSyntaxError) as exc:
        encrypted = "password" in str(exc).lower()
        raise DocumentUnreadable(Unreadable.ENCRYPTED if encrypted else Unreadable.CORRUPT) from exc


def _image(content: bytes, longest_side: int) -> Any:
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
    image.thumbnail((longest_side, longest_side))
    return image
