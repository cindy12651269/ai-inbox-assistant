"""LLM provider interface used by the triage flow.

A provider returns raw text plus usage. It may pass `request.schema` to the model as a structured
output constraint, but it does not parse or validate: the flow validates every response against
the Pydantic schema itself, so no provider can smuggle unvalidated output into a draft.

Providers must not retry on their own (SDK retries are switched off): every call the flow makes
is one audited call. Retries and fallback to a human are task 1.11.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class LLMRequest:
    task: str  # "classify", "urgency", "draft" or "vision_ocr"
    system: str
    prompt: str
    schema: type[BaseModel]  # the Pydantic model the reply must match
    images: tuple[bytes, ...] = ()  # PNG; needs a vision model
    max_output_tokens: int | None = None  # a reply cut off here is invalid JSON, so it is never trusted
    # False asks a thinking model to answer without its reasoning pass (Ollama only; others ignore it).
    think: bool | None = None


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str  # as reported by the provider (e.g. the exact snapshot), not just as configured
    # None when the provider did not report usage: unknown is stored as null, never a made-up zero.
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None  # None when the price or the usage is unknown: never a made-up zero

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens


class LLMProvider(Protocol):
    model: str  # configured model name; audited when a call raises before returning a response
    is_baseline: bool  # True for the offline keyword baseline, which is not a model
    # What besides the model name can change an answer: provider, endpoint, settings. Only ever
    # hashed into a cached step's key (domain.step_key): never stored or logged as it is.
    identity: Mapping[str, str | None]

    def complete(self, request: LLMRequest) -> LLMResponse: ...


class LLMRateLimited(RuntimeError):
    """The provider refused the call for being over its rate or daily limit."""


class LLMUnreachable(ConnectionError):
    """No connection to the provider. For an SDK whose errors only its own provider file may know."""


class LLMTimeout(TimeoutError):
    """The provider did not answer in time. As above."""


class LLMConfigError(ValueError):
    """The LLM settings are missing or inconsistent. The message names settings, never values."""
