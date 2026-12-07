"""Retrieval interfaces for the triage flow.

Task 1.7 replaces the KB stub with pgvector + full-text search and task 1.8 replaces the memory
stub with stored contact memory. The flow depends only on these protocols.
"""

from __future__ import annotations

from dataclasses import dataclass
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


class KnowledgeBase(Protocol):
    def search(self, org_id: str, query: str, k: int) -> list[Passage]: ...


class ContactMemory(Protocol):
    def recall(self, org_id: str, contact: str, k: int) -> list[MemoryItem]: ...
