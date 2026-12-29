"""Deterministic keyword baseline that speaks the same JSON as a real model.

It needs no network or API key, so the demo and the tests run offline. It is also the baseline the
eval (task 1.10) compares real models against. Cost is zero; token counts are a rough word count
so the audit columns are exercised.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal

from app.llm.base import LLMRequest, LLMResponse

MODEL_NAME = "keyword-baseline-v1"

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "complaint": (
        "damaged",
        "broken",
        "unacceptable",
        "never showed",
        "never arrived",
        "disappointed",
        "charged twice",
        "refund",
        "complaint",
        "wrong",
    ),
    "invoice": ("invoice", "receipt", "payment", "billing", "paid", "statement", "vat"),
    "scheduling": (
        "reschedule",
        "appointment",
        "booking",
        "book a",
        "available",
        "calendar",
        "move our",
        "slot",
        "visit on",
    ),
    "quote": ("quote", "pricing", "price", "how much", "cost", "estimate"),
}
_URGENT = ("urgent", "asap", "immediately", "today", "unacceptable", "legal", "lawyer")
_HIGH = ("damaged", "broken", "charged twice", "never showed", "never arrived", "overdue", "refund")
_LOW = ("no rush", "whenever", "newsletter", "thank you", "thanks for")

_PASSAGE = re.compile(r"^\[(?P<id>[a-z0-9][a-z0-9_-]*)\]", re.MULTILINE)
_SECTION = re.compile(r"^## Email\n(?P<email>.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)

_REPLIES = {
    "quote": "Thank you for your interest. We are preparing a quote and a colleague will follow up "
    "with the details.",
    "complaint": "We are sorry to hear about this. A member of our team is looking into it and will "
    "get back to you.",
    "invoice": "Thank you for your message about the invoice. Our accounts team is checking it and "
    "will reply shortly.",
    "scheduling": "Thank you for getting in touch about the appointment. We are checking availability "
    "and will confirm a time with you.",
    "other": "Thank you for your message. A member of our team will get back to you.",
}


def _email_text(prompt: str) -> str:
    m = _SECTION.search(prompt)
    return (m.group("email") if m else prompt).lower()


def classify(text: str) -> dict[str, object]:
    scores = {cat: sum(kw in text for kw in kws) for cat, kws in _CATEGORY_KEYWORDS.items()}
    best = max(scores, key=lambda c: scores[c])
    if scores[best] == 0:
        return {"category": "other", "confidence": 0.3, "rationale": "no category keywords found"}
    confidence = min(0.95, 0.5 + 0.15 * scores[best])
    return {
        "category": best,
        "confidence": round(confidence, 2),
        "rationale": f"{scores[best]} {best} keyword(s)",
    }


def urgency(text: str) -> dict[str, object]:
    for level, words in (("urgent", _URGENT), ("high", _HIGH), ("low", _LOW)):
        hits = [w for w in words if w in text]
        if hits:
            return {"level": level, "reasons": [f"mentions {w!r}" for w in hits]}
    return {"level": "normal", "reasons": []}


def draft(prompt: str) -> dict[str, object]:
    category = classify(_email_text(prompt))["category"]
    cited = _PASSAGE.findall(prompt)[:1]
    # The id stays out of the body: the customer reads the body, and the citation carries the id.
    return {"body": _REPLIES[str(category)], "cited_passage_ids": cited}


class KeywordLLM:
    """`LLMProvider` that answers with keyword rules instead of a model."""

    model = MODEL_NAME
    is_baseline = True
    identity = {"provider": "baseline"}

    def complete(self, request: LLMRequest) -> LLMResponse:
        if request.task == "classify":
            out = classify(_email_text(request.prompt))
        elif request.task == "urgency":
            out = urgency(_email_text(request.prompt))
        elif request.task == "draft":
            out = draft(request.prompt)
        else:
            raise ValueError(f"unknown task {request.task!r}")
        text = json.dumps(out)
        return LLMResponse(
            text=text,
            model=MODEL_NAME,
            input_tokens=len((request.system + request.prompt).split()),
            output_tokens=len(text.split()),
            cost_usd=Decimal("0"),
        )
