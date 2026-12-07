"""Prompts for the triage flow. Each step asks for JSON matching one Pydantic schema."""

from __future__ import annotations

import json
from collections.abc import Sequence

from pydantic import BaseModel

from app.domain.triage import Classification, DraftReply, Urgency
from app.flow.state import MessageView
from app.retrieval.base import MemoryItem, Passage

_JSON_ONLY = "Reply with one JSON object only, no prose, matching this JSON schema:\n"


def _system(role: str, schema: type[BaseModel]) -> str:
    return f"{role}\n\n{_JSON_ONLY}{json.dumps(schema.model_json_schema())}"


CLASSIFY_SYSTEM = _system(
    "You triage a small business's customer-service inbox. Classify the email as exactly one of: "
    "quote, complaint, invoice, scheduling, other.",
    Classification,
)
URGENCY_SYSTEM = _system(
    "You score how urgently a customer-service email needs a human reply: low, normal, high or "
    "urgent. Give short reasons.",
    Urgency,
)
DRAFT_SYSTEM = _system(
    "You draft a short, polite reply for a human to review. Use only the knowledge-base passages "
    "given, and list the id of every passage you relied on in cited_passage_ids. Do not promise "
    "refunds, discounts, prices, amounts or dates: a human decides those. Never repeat personal "
    "data such as email addresses or phone numbers.",
    DraftReply,
)


def email_section(message: MessageView) -> str:
    return f"## Email\nFrom: {message.sender}\nSubject: {message.subject}\n\n{message.body}\n"


def classify_prompt(message: MessageView) -> str:
    return email_section(message)


def urgency_prompt(message: MessageView, classification: Classification) -> str:
    return f"{email_section(message)}\n## Category\n{classification.category.value}\n"


def draft_prompt(
    message: MessageView,
    classification: Classification,
    urgency: Urgency,
    passages: Sequence[Passage],
    memories: Sequence[MemoryItem],
) -> str:
    kb = "\n".join(f"[{p.id}] ({p.source}) {p.text}" for p in passages) or "(none)"
    mem = "\n".join(f"- {m.text} (source: {m.source})" for m in memories) or "(none)"
    return (
        f"{email_section(message)}\n"
        f"## Category\n{classification.category.value}\n\n"
        f"## Urgency\n{urgency.level.value}\n\n"
        f"## Knowledge base\n{kb}\n\n"
        f"## Contact memory\n{mem}\n"
    )
