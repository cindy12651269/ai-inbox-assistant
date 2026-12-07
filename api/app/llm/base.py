"""LLM provider interface used by the triage flow.

A provider returns raw text plus usage. It may pass `request.schema` to the model as a structured
output constraint, but it does not parse or validate: the flow validates every response against
the Pydantic schema itself, so no provider can smuggle unvalidated output into a draft.

Providers must not retry on their own (SDK retries are switched off): every call the flow makes
is one audited call. Retries and fallback to a human are task 1.11.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class LLMRequest:
    task: str  # "classify", "urgency" or "draft"
    system: str
    prompt: str
    schema: type[BaseModel]  # the Pydantic model the reply must match


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str  # as reported by the provider (e.g. the exact snapshot), not just as configured
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None  # None when the price is unknown: never a made-up zero

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMProvider(Protocol):
    model: str  # configured model name; audited when a call raises before returning a response
    is_baseline: bool  # True for the offline keyword baseline, which is not a model

    def complete(self, request: LLMRequest) -> LLMResponse: ...


class LLMConfigError(ValueError):
    """The LLM settings are missing or inconsistent. The message names settings, never values."""
