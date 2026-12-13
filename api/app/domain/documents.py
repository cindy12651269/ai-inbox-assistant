"""Which attachments may be stored: size, count and content type (ADR 0008).

The content type is decided by the file's first bytes. The sender's declared type and the file name
only decide whether a file is worth downloading at all.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

from app.domain.mail import InboundAttachment

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENTS_PER_MESSAGE = 10
MAX_FILENAME = 255

PDF, PNG, JPEG = "application/pdf", "image/png", "image/jpeg"
ALLOWED_TYPES = (PDF, PNG, JPEG)
_ALLOWED_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg")
# The PDF header may follow a little junk; readers accept it anywhere in the first 1024 bytes.
_PDF_HEADER_WINDOW = 1024


class Rejection(StrEnum):
    TOO_LARGE = "too_large"
    TOO_MANY = "too_many"
    TYPE_NOT_ALLOWED = "type_not_allowed"
    EMPTY = "empty"
    INLINE_IMAGE = "inline_image"  # signature logos and other images shown inside the body


@dataclass(frozen=True)
class CheckedFile:
    """A downloaded file that passed every check."""

    filename: str
    content_type: str
    content: bytes
    sha256: str


def sniff(content: bytes) -> str | None:
    """The allowed content type these bytes really are, or None."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if content.startswith(b"\xff\xd8\xff"):
        return JPEG
    if b"%PDF-" in content[:_PDF_HEADER_WINDOW]:
        return PDF
    return None


_EXTENSION = {PDF: "pdf", PNG: "png", JPEG: "jpg"}


def download_type(content_type: str) -> tuple[str, str]:
    """The Content-Type and file extension to serve a stored document with. Anything outside the
    allowlist is served as opaque bytes, so a browser never renders it."""
    if content_type in _EXTENSION:
        return content_type, _EXTENSION[content_type]
    return "application/octet-stream", "bin"


def clean_filename(name: str) -> str:
    """The name without control characters, at most MAX_FILENAME long. For display only."""
    return "".join(c for c in name if c.isprintable())[:MAX_FILENAME]


def precheck(attachment: InboundAttachment) -> Rejection | None:
    """Refuse what can be refused without downloading it."""
    declared = attachment.content_type.split(";")[0].strip().lower()
    if attachment.inline and declared.startswith("image/"):
        return Rejection.INLINE_IMAGE
    if declared not in ALLOWED_TYPES and not attachment.filename.lower().endswith(_ALLOWED_EXTENSIONS):
        return Rejection.TYPE_NOT_ALLOWED
    if attachment.size is not None and attachment.size > MAX_DOCUMENT_BYTES:
        return Rejection.TOO_LARGE
    return None


def check_content(filename: str, content: bytes) -> CheckedFile | Rejection:
    """Check the downloaded bytes; the declared size and type are never trusted."""
    if not content:
        return Rejection.EMPTY
    if len(content) > MAX_DOCUMENT_BYTES:
        return Rejection.TOO_LARGE
    content_type = sniff(content)
    if content_type is None:
        return Rejection.TYPE_NOT_ALLOWED
    return CheckedFile(clean_filename(filename), content_type, content, hashlib.sha256(content).hexdigest())
