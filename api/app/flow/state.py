"""State and dependencies shared by the triage graph's nodes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, TypedDict

from app.domain.guardrail import GuardrailResult
from app.domain.triage import Classification, DraftReply, Urgency
from app.llm.base import LLMProvider
from app.retrieval.base import ContactMemory, KnowledgeBase, MemoryItem, Passage

DEFAULT_LLM_TIMEOUT_S = 60.0
LLM_CALLS_PER_RUN = 4  # classify, urgency, the query embedding, draft
MIN_CLAIM_LEASE = timedelta(minutes=10)


def claim_lease_for(llm_timeout_s: float) -> timedelta:
    """A claim lease of twice the configured timeout for every LLM call of a run, plus a minute
    for retrieval and the database, and never under 10 minutes. Derived from the timeout so that
    raising LLM_TIMEOUT_SECONDS (a slow local model) never lets a live run be taken over.

    The timeout is per HTTP phase, not a hard cap on a call, hence the factor of two. It is a
    margin, not a guarantee: if a run is ever taken over, its write is refused (ClaimLostError).
    """
    worst_case = timedelta(seconds=2 * LLM_CALLS_PER_RUN * llm_timeout_s + 60)
    return max(MIN_CLAIM_LEASE, worst_case)


@dataclass(frozen=True)
class MessageView:
    """The fields of a stored message the flow reads. Nodes never touch the database."""

    id: uuid.UUID
    org_id: str
    sender: str
    subject: str
    body: str


@dataclass(frozen=True)
class FlowDeps:
    llm: LLMProvider
    kb: KnowledgeBase
    memory: ContactMemory
    max_output_tokens: int | None = None  # per LLM call; None leaves the provider's own limit
    kb_k: int = 3
    memory_k: int = 5
    actor: str = "agent:triage"
    # How old a `processing` claim must be before another run may take it over (ADR 0006).
    claim_lease: timedelta = field(default_factory=lambda: claim_lease_for(DEFAULT_LLM_TIMEOUT_S))


@dataclass
class AuditBuffer:
    """Audit entries (keyword arguments for `db.audit.record`) collected while the graph runs.

    The service writes them in the same transaction as the draft. If the run fails, it writes them
    after the rollback, so an LLM call is never left without its audit row.
    """

    entries: list[dict[str, Any]] = field(default_factory=list)

    def add(self, **kwargs: Any) -> None:
        self.entries.append(kwargs)


class TriageState(TypedDict, total=False):
    message: MessageView
    classification: Classification
    urgency: Urgency
    passages: list[Passage]
    memories: list[MemoryItem]
    draft: DraftReply
    draft_model: str
    guardrail: GuardrailResult
    draft_id: uuid.UUID
    # Set when a step's output failed validation: the run ends at needs_human, before any draft.
    failed_step: str
    failure: str
    outcome: str  # "pending_review" or "needs_human"
