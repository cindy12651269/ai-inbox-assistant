"""Structured outputs of the triage flow (task 1.4).

The LLM returns JSON text; these Pydantic models are the only way it enters the flow. Anything that
does not validate stops the flow before the draft step and goes to a human.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Category(StrEnum):
    QUOTE = "quote"
    COMPLAINT = "complaint"
    INVOICE = "invoice"
    SCHEDULING = "scheduling"
    OTHER = "other"


class UrgencyLevel(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class _Strict(BaseModel):
    # Unknown keys are an invalid output, not something to silently drop.
    model_config = ConfigDict(extra="forbid", frozen=True)


class Classification(_Strict):
    category: Category
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(min_length=1, max_length=500)


class Urgency(_Strict):
    level: UrgencyLevel
    reasons: list[str] = Field(default_factory=list, max_length=10)


class DraftReply(_Strict):
    body: str = Field(min_length=1, max_length=5000)
    cited_passage_ids: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("draft body is blank")
        return value
