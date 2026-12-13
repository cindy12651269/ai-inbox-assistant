"""Stand-in until the real contact memory (1.8) exists."""

from __future__ import annotations

from app.retrieval.base import MemoryItem


class EmptyContactMemory:
    """No memories yet: task 1.8 stores and recalls them."""

    def recall(self, org_id: str, contact: str, k: int) -> list[MemoryItem]:
        return []
