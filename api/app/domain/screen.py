"""A picture of a person's screen, and the task a model proposes from it (task 5.2, ADR 0044). Pure.

The picture is untrusted: it is whatever page the person was on. All a model can do with it is fill the
two fields of `ScreenTask`, and a person decides what becomes of them.
"""

from __future__ import annotations

import struct
import unicodedata
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from app.domain.documents import PNG, sniff
from app.domain.pii import mask
from app.domain.tasks import MAX_TITLE
from app.domain.triage import UrgencyLevel

MAX_SCREEN_BYTES = 10_000_000  # extension/src/screen.ts has the same number
MAX_SCREEN_PIXELS = 25_000_000  # a 6K display is 20 million


class ScreenRefused(ValueError):
    """Not a picture that is taken. The message quotes nothing of it."""


def check_screen(content: bytes) -> None:
    """A PNG of an acceptable size in pixels, by its first bytes alone: nothing is decoded."""
    if sniff(content) != PNG or len(content) < 24 or content[12:16] != b"IHDR":
        raise ScreenRefused("the picture must be a PNG")
    width, height = struct.unpack(">II", content[16:24])
    if not width or not height:
        raise ScreenRefused("the picture must be a PNG")
    if width * height > MAX_SCREEN_PIXELS:
        raise ScreenRefused(f"the picture has more than {MAX_SCREEN_PIXELS} pixels")


class ScreenTask(BaseModel):
    """All that a model may answer."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE)]
    urgency: UrgencyLevel

    @field_validator("title")
    @classmethod
    def _one_visible_line(cls, title: str) -> str:
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in title):
            raise ValueError("control or hidden character")
        return title

    @property
    def masked_title(self) -> str:
        """As `POST /tasks` would store it, so the person sees that before they decide."""
        return mask(self.title)[:MAX_TITLE]


@dataclass(frozen=True)
class ReadBy:
    """Who gets to see the picture. The person is told before it leaves the browser."""

    kind: Literal["own", "outside"]  # a model on the API server's computer, or someone's service
    name: str | None = None  # of the outside service


_OWN_COMPUTER = ("localhost", "127.0.0.1", "::1", "host.docker.internal")


def read_by(provider: str, base_url: str | None, model: str) -> ReadBy:
    """Only an address that is surely this computer counts as its own; any other is named."""
    if provider == "ollama" and model.endswith(("-cloud", ":cloud")):
        return ReadBy("outside", "Ollama Cloud")  # the local server passes these on
    host = urlsplit(base_url).hostname if base_url else None
    if host in _OWN_COMPUTER:
        return ReadBy("own")
    if provider == "openai" and host in (None, "api.openai.com"):
        return ReadBy("outside", "OpenAI")
    return ReadBy("outside", host or "unknown")
