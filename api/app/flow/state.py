"""State and dependencies shared by the triage graph's nodes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, TypedDict

from app.domain.guardrail import GuardrailResult
from app.domain.triage import Classification, DraftReply, Urgency
from app.llm.base import LLMProvider
from app.retrieval.base import ContactMemory, KnowledgeBase, MemoryItem, Passage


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
    kb_k: int = 3
    memory_k: int = 5
    actor: str = "agent:triage"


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
