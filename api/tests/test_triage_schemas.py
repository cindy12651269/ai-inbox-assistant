import json

import pytest
from pydantic import ValidationError

from app.domain.triage import Category, Classification, DraftReply, Urgency, UrgencyLevel
from app.llm.base import LLMRequest
from app.llm.keyword import MODEL_NAME, KeywordLLM


def test_valid_classification_parses():
    c = Classification.model_validate_json('{"category": "invoice", "confidence": 0.8, "rationale": "x"}')
    assert c.category is Category.INVOICE


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        '{"category": "spam", "confidence": 0.5, "rationale": "x"}',  # unknown category
        '{"category": "quote", "confidence": 1.5, "rationale": "x"}',  # out of range
        '{"category": "quote", "confidence": 0.5}',  # missing field
        '{"category": "quote", "confidence": 0.5, "rationale": "x", "send_now": true}',  # extra key
        '{"category": "quote", "confidence": 0.5, "rationale": ""}',
    ],
)
def test_invalid_classification_is_rejected(raw):
    with pytest.raises(ValidationError):
        Classification.model_validate_json(raw)


def test_urgency_levels():
    assert Urgency.model_validate_json('{"level": "urgent"}').level is UrgencyLevel.URGENT
    with pytest.raises(ValidationError):
        Urgency.model_validate_json('{"level": "critical", "reasons": []}')


@pytest.mark.parametrize("body", ["", "   \n"])
def test_blank_draft_is_rejected(body):
    with pytest.raises(ValidationError):
        DraftReply.model_validate_json(json.dumps({"body": body, "cited_passage_ids": []}))


def test_keyword_llm_speaks_the_schemas():
    llm = KeywordLLM()
    prompt = "## Email\nFrom: a@example.com\nSubject: Invoice copy\n\nPlease resend the invoice ASAP.\n"
    c = llm.complete(LLMRequest("classify", "sys", prompt, Classification))
    u = llm.complete(LLMRequest("urgency", "sys", prompt, Urgency))
    kb = "\n## Knowledge base\n[kb-billing] (x) text\n"
    d = llm.complete(LLMRequest("draft", "sys", prompt + kb, DraftReply))
    assert Classification.model_validate_json(c.text).category is Category.INVOICE
    assert Urgency.model_validate_json(u.text).level is UrgencyLevel.URGENT
    reply = DraftReply.model_validate_json(d.text)
    assert reply.cited_passage_ids == ["kb-billing"]
    assert c.model == MODEL_NAME and c.input_tokens > 0 and c.cost_usd == 0
    assert llm.is_baseline


def test_keyword_llm_rejects_unknown_tasks():
    with pytest.raises(ValueError):
        KeywordLLM().complete(LLMRequest("summarise", "", "", Classification))
