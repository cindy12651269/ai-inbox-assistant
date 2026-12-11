"""Turn a stored file into page images, for every OCR backend.

Files come from strangers, so pages, pixels and time are all bounded. PDFs need poppler (`pdfinfo` and
`pdftoppm`). The Python libraries are imported lazily.
"""

from __future__ import annotations

import io
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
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
    from pdf2image import exceptions as errors
    from pdf2image import pdfinfo_from_bytes

    try:
        count = int(pdfinfo_from_bytes(content, timeout=PDF_TIMEOUT_S)["Pages"])
        if count > MAX_PAGES:
            raise DocumentUnreadable(Unreadable.TOO_MANY_PAGES)
        if count < 1:
            raise DocumentUnreadable(Unreadable.CORRUPT)
        for n in range(1, count + 1):
            yield _render_page(content, n, longest_side)
    except errors.PDFInfoNotInstalledError as exc:
        raise OcrUnavailable(INSTALL_POPPLER) from exc
    except errors.PDFPopplerTimeoutError as exc:
        raise DocumentUnreadable(Unreadable.TIMEOUT) from exc
    except (errors.PDFPageCountError, errors.PDFSyntaxError) as exc:
        encrypted = "password" in str(exc).lower()
        raise DocumentUnreadable(Unreadable.ENCRYPTED if encrypted else Unreadable.CORRUPT) from exc


def _render_page(content: bytes, number: int, longest_side: int) -> Any:
    """One page through `pdftoppm`. Not pdf2image: its render runs `pdfinfo` again with no time limit.

    `subprocess.run` kills the program on a timeout, and the directory is removed however this ends.
    """
    from PIL import Image

    with tempfile.TemporaryDirectory(prefix="ocr-") as directory:
        source, target = Path(directory, "in.pdf"), Path(directory, "page")
        source.write_bytes(content)
        page = str(number)
        command = ["pdftoppm", "-f", page, "-l", page, "-scale-to", str(longest_side), "-gray", "-singlefile"]
        try:
            done = subprocess.run(
                [*command, str(source), str(target)], capture_output=True, timeout=PDF_TIMEOUT_S
            )
        except FileNotFoundError as exc:
            raise OcrUnavailable(INSTALL_POPPLER) from exc
        except subprocess.TimeoutExpired as exc:
            raise DocumentUnreadable(Unreadable.TIMEOUT) from exc
        output = target.with_suffix(".pgm")
        if done.returncode != 0 or not output.exists():
            raise DocumentUnreadable(Unreadable.CORRUPT)
        with Image.open(output) as image:
            image.load()
            return image.copy()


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
