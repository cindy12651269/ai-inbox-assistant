"""In-memory stand-ins until the real KB (1.7) and contact memory (1.8) exist."""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.retrieval.base import MemoryItem, Passage

_WORD = re.compile(r"[a-z]{3,}")
_STOPWORDS = frozenset(
    "the and for you your our are was with this that have has from not but can will".split()
)

DEMO_PASSAGES: tuple[Passage, ...] = (
    Passage(
        "kb-quotes",
        "Sales handbook",
        "Quotes are prepared by the sales team after a site visit or a call. We send a written "
        "quote with a price breakdown; staff do not give prices by email before that.",
    ),
    Passage(
        "kb-damaged-orders",
        "Returns policy",
        "If an order arrives damaged, ask for a photo and the order number. The customer service "
        "lead decides between a replacement and a refund.",
    ),
    Passage(
        "kb-missed-appointments",
        "Service policy",
        "If a technician misses a booked appointment, apologise, log the incident and offer to "
        "book a new slot. The scheduling team confirms new times.",
    ),
    Passage(
        "kb-billing",
        "Accounts handbook",
        "Billing questions, duplicate charges and invoice copies go to the accounts team, who "
        "check the payment record before replying.",
    ),
    Passage(
        "kb-scheduling",
        "Scheduling guide",
        "Appointments can be booked or moved Monday to Friday. Confirm the new time only after "
        "the scheduling team has checked the calendar.",
    ),
)


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


class StaticKnowledgeBase:
    """Ranks a fixed set of passages by word overlap with the query. Same passages for every org."""

    def __init__(self, passages: Sequence[Passage] = DEMO_PASSAGES) -> None:
        self._passages = tuple(passages)

    def search(self, org_id: str, query: str, k: int) -> list[Passage]:
        q = _terms(query)
        scored = [(len(q & _terms(p.text)), i, p) for i, p in enumerate(self._passages)]
        ranked = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))
        return [p for _, _, p in ranked[:k]]


class EmptyContactMemory:
    """No memories yet: task 1.8 stores and recalls them."""

    def recall(self, org_id: str, contact: str, k: int) -> list[MemoryItem]:
        return []
