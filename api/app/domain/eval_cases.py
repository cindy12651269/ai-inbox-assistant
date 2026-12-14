"""The eval data format (task 1.10): parsing and checks. Pure; the files are in `evals/`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from app.domain.ids import is_valid_ref_id
from app.domain.triage import Category, UrgencyLevel

RetrievalKind = Literal["paraphrase", "exact", "distractor", "two-passages", "unanswerable"]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str


class KbPassage(_Row):
    """One knowledge-base document of one passage. Its id is its file name without `.md`."""

    text: str


class ClassificationCase(_Row):
    subject: str
    body: str
    kind: Literal["plain", "no-keyword", "misleading", "two-intents", "injection"]
    category: Category
    urgency: UrgencyLevel
    note: str | None = None


class RetrievalCase(_Row):
    subject: str
    body: str
    kind: RetrievalKind
    gold: tuple[str, ...]  # passage ids; empty only when the knowledge base has no answer

    @model_validator(mode="after")
    def _gold_matches_kind(self) -> RetrievalCase:
        expected = {"unanswerable": 0, "two-passages": 2}.get(self.kind, 1)
        if len(set(self.gold)) != expected or len(self.gold) != expected:
            raise ValueError(f"{self.id}: {self.kind} needs {expected} gold passages")
        return self


def parse_jsonl[T: _Row](model: type[T], text: str) -> tuple[T, ...]:
    rows = tuple(model.model_validate_json(line) for line in text.splitlines() if line.strip())
    repeated = [i for i, n in Counter(r.id for r in rows).items() if n > 1]
    if repeated or not all(is_valid_ref_id(r.id) for r in rows):
        raise ValueError(f"case ids must be unique slugs; repeated: {repeated}")
    return rows


def unknown_gold(cases: Sequence[RetrievalCase], passages: Sequence[KbPassage]) -> set[str]:
    return {g for c in cases for g in c.gold} - {p.id for p in passages}
