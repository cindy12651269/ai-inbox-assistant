"""State and dependencies shared by the triage graph's nodes."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, TypedDict

from app.domain.guardrail import GuardrailResult
from app.domain.notify import Notifier
from app.domain.triage import Classification, DraftReply, Urgency
from app.llm.base import LLMProvider
from app.retrieval.base import ContactMemory, KnowledgeBase, MemoryItem, Passage

if TYPE_CHECKING:
    from app.services.triage_steps import StepStore

DEFAULT_LLM_TIMEOUT_S = 60.0
LLM_CALLS_PER_RUN = 4  # classify, urgency, the query embedding, draft
MAX_LLM_ATTEMPTS = 3  # per step: the first call and up to two retries (task 1.11, ADR 0019)
RETRY_BACKOFF_S = 1.0  # before retry n the flow waits RETRY_BACKOFF_S * 2 ** (n - 1)
MIN_CLAIM_LEASE = timedelta(minutes=10)


def claim_lease_for(llm_timeout_s: float, attempts: int = MAX_LLM_ATTEMPTS) -> timedelta:
    """A claim lease of twice the configured timeout for every LLM call of a run, plus a minute
    for retrieval and the database, and never under 10 minutes. Derived from the timeout so that
    raising LLM_TIMEOUT_SECONDS (a slow local model) never lets a live run be taken over.

    The timeout is per HTTP phase, not a hard cap on a call, hence the factor of two. It is a
    margin, not a guarantee: if a run is ever taken over, its write is refused (ClaimLostError).
    """
    backoff = LLM_CALLS_PER_RUN * RETRY_BACKOFF_S * (2 ** max(attempts - 1, 0) - 1)
    worst_case = timedelta(seconds=2 * LLM_CALLS_PER_RUN * attempts * llm_timeout_s + backoff + 60)
    return max(MIN_CLAIM_LEASE, worst_case)


class ClaimLostError(RuntimeError):
    """The run's claim on the message was taken over before it could store a step or its outcome."""


@dataclass(frozen=True)
class MessageView:
    """The fields of a stored message the flow reads. Nodes never touch the database."""

    id: uuid.UUID
    org_id: str
    sender: str
    subject: str
    body: str
    source: str = "email"  # anything else: the sender's address is unverified


@dataclass(frozen=True)
class FlowDeps:
    llm: LLMProvider
    kb: KnowledgeBase
    memory: ContactMemory
    max_output_tokens: int | None = None  # per LLM call; None leaves the provider's own limit
    # Calls per step before the run falls back to a human. 1 = no retry (the eval uses it).
    llm_max_attempts: int = MAX_LLM_ATTEMPTS
    # True in the background worker: a timeout or connection failure ends the run at once, so the
    # message goes back to `new` and waits, instead of going to a human (ADR 0029).
    defer_outages: bool = False
    sleep: Callable[[float], None] = time.sleep  # tests replace it, so a retry never waits
    kb_k: int = 3
    memory_k: int = 5
    actor: str = "agent:triage"
    # Urgent messages get a task and a notice when a notifier is set (ADR 0022). None: neither.
    notifier: Notifier | None = None
    notice_link_base: str | None = None
    # Stored step outputs, so that a run after a failure calls the model only for what is missing
    # (ADR 0030). None: every run calls the model for every step (the demo, the eval).
    steps: StepStore | None = None
    # How old a `processing` claim must be before another run may take it over (ADR 0006).
    claim_lease: timedelta = field(default_factory=lambda: claim_lease_for(DEFAULT_LLM_TIMEOUT_S))


@dataclass
class AuditBuffer:
    """Audit entries (keyword arguments for `db.audit.record`) collected while the graph runs.

    The service writes them in the same transaction as the draft. If the run fails, it writes them
    after the rollback, so an LLM call is never left without its audit row. A stored step takes its
    own entries out: they are committed with it.
    """

    entries: list[dict[str, Any]] = field(default_factory=list)
    replies: int = 0  # model calls that were answered; a reused step makes none
    # `row_id`s of entries already tried: the database may hold them although the write failed.
    unsure: set[uuid.UUID] = field(default_factory=set)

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
