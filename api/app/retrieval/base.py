"""Retrieval interfaces for the triage flow.

The KB is `retrieval.postgres` (pgvector + full-text, ADR 0014); task 1.8 replaces the memory stub
with stored contact memory. The flow depends only on these protocols.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class Passage:
    # Lowercase slug or UUID (`domain.ids.is_valid_ref_id`): cited in drafts and stored unmasked in
    # audit refs. The flow drops passages and memories whose id breaks the rule.
    id: str
    source: str
    text: str


@dataclass(frozen=True)
class MemoryItem:
    id: str  # same rule as Passage.id
    text: str
    source: str


@dataclass(frozen=True)
class ModelCall:
    """A model call a search made, for the caller to audit. Counts only, never text."""

    model: str
    latency_ms: int
    tokens: int | None = None
    cost_usd: Decimal | None = None
    error: str | None = None  # the exception class, when the call failed


OnModelCall = Callable[[ModelCall], None]


class KnowledgeBase(Protocol):
    def search(self, org_id: str, query: str, k: int, *, on_call: OnModelCall) -> list[Passage]:
        """`on_call` is told about every model call, also one that then fails the search."""
        ...


class ContactMemory(Protocol):
    def recall(self, org_id: str, contact: str, k: int) -> list[MemoryItem]: ...
