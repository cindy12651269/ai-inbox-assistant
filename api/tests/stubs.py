"""A knowledge base for flow tests: fixed passages, ranked by word overlap, no database or model."""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.fixtures import KB_DIR
from app.retrieval.base import OnModelCall, Passage

_WORD = re.compile(r"[a-z]{3,}")
_STOPWORDS = frozenset(
    "the and for you your our are was with this that have has from not but can will".split()
)

PASSAGES: tuple[Passage, ...] = (
    Passage("kb-quotes", "Sales handbook", "Quotes are prepared by the sales team after a site visit."),
    Passage(
        "kb-damaged-orders",
        "Returns policy",
        "If an order arrives damaged, ask for a photo and the order number.",
    ),
    Passage("kb-billing", "Accounts handbook", "Billing questions and invoice copies go to accounts."),
    Passage("kb-scheduling", "Scheduling guide", "Appointments can be booked or moved Monday to Friday."),
)

# The demo knowledge base that `seed_demo` ingests, one passage per file.
DEMO_KB: tuple[Passage, ...] = tuple(
    Passage(f"kb-{path.stem}", path.stem, path.read_text()) for path in sorted(KB_DIR.glob("*.md"))
)


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


class StaticKnowledgeBase:
    def __init__(self, passages: Sequence[Passage] = PASSAGES) -> None:
        self._passages = tuple(passages)

    def search(self, org_id: str, query: str, k: int, *, on_call: OnModelCall) -> list[Passage]:
        q = _terms(query)
        scored = [(len(q & _terms(p.text)), i, p) for i, p in enumerate(self._passages)]
        ranked = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))
        return [p for _, _, p in ranked[:k]]
