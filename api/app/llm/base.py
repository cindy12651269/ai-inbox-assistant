"""LLM client interface used by the triage flow.

A client returns raw text plus usage. It does not parse or validate: the flow validates every
response against a Pydantic schema, so a client cannot smuggle unvalidated output into a draft.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class LLMRequest:
    task: str  # "classify", "urgency" or "draft"
    system: str
    prompt: str


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMClient(Protocol):
    model: str  # audited when a call raises before returning a response

    def complete(self, request: LLMRequest) -> LLMResponse: ...
