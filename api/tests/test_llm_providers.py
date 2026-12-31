"""OpenAI and Ollama providers over mocked HTTP: no request ever leaves the process."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import httpx2
import openai
import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditLog, DraftRecord, Message
from app.domain.triage import Classification, DraftReply, Urgency
from app.flow.state import FlowDeps
from app.llm.base import LLMConfigError, LLMRequest
from app.llm.factory import describe, make_llm
from app.llm.keyword import KeywordLLM
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAIProvider
from app.llm.schema import provider_schema
from app.retrieval.stub import EmptyContactMemory
from app.services.triage import triage_message
from tests.conftest import new_session
from tests.stubs import StaticKnowledgeBase

CLASSIFY = {"category": "complaint", "confidence": 0.9, "rationale": "damaged"}
URGENCY = {"level": "high", "reasons": ["damaged"]}
DRAFT = {"body": "Sorry to hear that; our team is on it.", "cited_passage_ids": ["kb-damaged-orders"]}
REPLIES = {"Classification": CLASSIFY, "Urgency": URGENCY, "DraftReply": DRAFT}


# --- schema ---------------------------------------------------------------------------------


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


@pytest.mark.parametrize("model", [Classification, Urgency, DraftReply])
def test_provider_schema_is_closed_and_self_contained(model):
    schema = provider_schema(model)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    for node in _walk(schema):
        if node.get("type") == "object" and "properties" in node:
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
    assert set(schema["properties"]) == set(model.model_fields)


def test_provider_schema_keeps_enums_and_property_names_that_look_like_keywords():
    from pydantic import BaseModel

    class Odd(BaseModel):
        title: str
        format: int

    assert set(provider_schema(Odd)["properties"]) == {"title", "format"}
    assert provider_schema(Classification)["properties"]["category"]["enum"] == [
        "quote",
        "complaint",
        "invoice",
        "scheduling",
        "other",
    ]


# --- OpenAI ---------------------------------------------------------------------------------


def _openai_reply(content, model="gpt-test-2026-01-01", prompt_tokens=200, completion_tokens=40):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class OpenAIStub:
    """Mock transport for the OpenAI SDK. Answers by schema name, or with a fixed handler."""

    def __init__(self, handler=None, overrides=None):
        self.requests: list[httpx2.Request] = []
        self.handler = handler
        self.overrides = overrides or {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.handler:
            return self.handler(request)
        name = json.loads(request.content)["response_format"]["json_schema"]["name"]
        content = self.overrides.get(name, json.dumps(REPLIES[name]))
        return httpx2.Response(200, json=_openai_reply(content))

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def _openai(stub, prices=(Decimal("2.50"), Decimal("10.00"))) -> OpenAIProvider:
    return OpenAIProvider(
        api_key="sk-test",
        model="gpt-test",
        timeout_s=5,
        input_usd_per_mtok=prices[0],
        output_usd_per_mtok=prices[1],
        http_client=httpx2.Client(transport=httpx2.MockTransport(stub)),
    )


def _req(schema=Classification):
    return LLMRequest("classify", "system text", "## Email\nhello", schema)


def test_openai_sends_strict_json_schema_and_reports_real_usage():
    stub = OpenAIStub()
    resp = _openai(stub).complete(_req())

    [request] = stub.requests
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    [body] = stub.bodies()
    assert body["model"] == "gpt-test"
    assert body["messages"] == [
        {"role": "system", "content": "system text"},
        {"role": "user", "content": "## Email\nhello"},
    ]
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "Classification" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"] == provider_schema(Classification)

    assert json.loads(resp.text) == CLASSIFY
    assert resp.model == "gpt-test-2026-01-01"  # the snapshot the API reports, not the alias
    assert (resp.input_tokens, resp.output_tokens) == (200, 40)
    # 200 * 2.50 / 1M + 40 * 10.00 / 1M
    assert resp.cost_usd == Decimal("0.0009")


def test_openai_cost_is_unknown_without_prices_never_zero():
    assert _openai(OpenAIStub(), prices=(None, None)).complete(_req()).cost_usd is None


def _without_usage(request):
    reply = _openai_reply(json.dumps(CLASSIFY))
    del reply["usage"]
    return httpx2.Response(200, json=reply)


def test_openai_reply_without_usage_records_unknown_tokens_and_cost_never_zero():
    resp = _openai(OpenAIStub(_without_usage)).complete(_req())
    assert (resp.input_tokens, resp.output_tokens, resp.total_tokens, resp.cost_usd) == (
        None,
        None,
        None,
        None,
    )


def test_openai_reply_with_null_usage_records_unknown_tokens_and_cost():
    def null_usage(request):
        reply = _openai_reply(json.dumps(CLASSIFY))
        reply["usage"] = None
        return httpx2.Response(200, json=reply)

    resp = _openai(OpenAIStub(null_usage)).complete(_req())
    assert (resp.total_tokens, resp.cost_usd) == (None, None)


def test_openai_reply_with_zero_usage_is_a_real_zero():
    resp = _openai(
        OpenAIStub(
            lambda r: httpx2.Response(200, json=_openai_reply("{}", prompt_tokens=0, completion_tokens=0))
        )
    ).complete(_req())
    assert (resp.total_tokens, resp.cost_usd) == (0, Decimal("0"))


def test_openai_refusal_becomes_empty_text():
    def refuse(request):
        reply = _openai_reply(None)
        reply["choices"][0]["message"]["refusal"] = "I can't help with that."
        return httpx2.Response(200, json=reply)

    assert _openai(OpenAIStub(refuse)).complete(_req()).text == ""


def test_openai_timeout_raises_after_exactly_one_request():
    def slow(request):
        raise httpx2.ReadTimeout("slow", request=request)

    stub = OpenAIStub(slow)
    with pytest.raises(openai.APITimeoutError):
        _openai(stub).complete(_req())
    assert len(stub.requests) == 1  # the SDK's own retries are off


def test_openai_server_error_is_not_retried_by_the_sdk():
    stub = OpenAIStub(lambda r: httpx2.Response(503, json={"error": {"message": "overloaded"}}))
    with pytest.raises(openai.APIStatusError):
        _openai(stub).complete(_req())
    assert len(stub.requests) == 1


# --- Ollama ---------------------------------------------------------------------------------


class OllamaStub:
    def __init__(self, handler=None):
        self.requests: list[httpx.Request] = []
        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.handler:
            return self.handler(request)
        reply = {
            "model": "llama-test:8b",
            "message": {"role": "assistant", "content": json.dumps(CLASSIFY)},
            "done": True,
            "prompt_eval_count": 150,
            "eval_count": 30,
        }
        return httpx.Response(200, json=reply)


def _ollama(stub) -> OllamaProvider:
    return OllamaProvider(
        base_url="http://ollama.test:11434",
        model="llama-test",
        timeout_s=5,
        transport=httpx.MockTransport(stub),
    )


def test_ollama_sends_schema_format_and_reports_usage():
    stub = OllamaStub()
    resp = _ollama(stub).complete(_req())

    [request] = stub.requests
    assert str(request.url) == "http://ollama.test:11434/api/chat"
    body = json.loads(request.content)
    assert body["model"] == "llama-test" and body["stream"] is False
    assert body["format"] == provider_schema(Classification)
    assert body["options"]["temperature"] == 0
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert json.loads(resp.text) == CLASSIFY
    assert (resp.model, resp.input_tokens, resp.output_tokens) == ("llama-test:8b", 150, 30)
    assert resp.cost_usd == Decimal("0")


def test_ollama_reply_without_counts_records_unknown_tokens():
    def no_counts(request):
        return httpx.Response(200, json={"model": "llama-test:8b", "message": {"content": "{}"}})

    resp = _ollama(OllamaStub(no_counts)).complete(_req())
    assert (resp.input_tokens, resp.output_tokens, resp.total_tokens) == (None, None, None)
    assert resp.cost_usd == Decimal("0")  # local: free even when the counts are unknown


def test_ollama_http_error_raises():
    stub = OllamaStub(lambda r: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(httpx.HTTPStatusError):
        _ollama(stub).complete(_req())


def test_ollama_timeout_raises_after_one_request():
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    stub = OllamaStub(slow)
    with pytest.raises(httpx.TimeoutException):
        _ollama(stub).complete(_req())
    assert len(stub.requests) == 1


# --- settings and factory -------------------------------------------------------------------


def _settings(**env):
    return Settings.from_env({k.upper(): v for k, v in env.items()})


def test_no_provider_configured_means_offline_baseline():
    llm = make_llm(_settings())
    assert isinstance(llm, KeywordLLM) and llm.is_baseline
    assert describe(llm, _settings()) == (
        "llm=keyword-baseline-v1 (offline keyword baseline, not a model; no LLM provider configured)"
    )
    explicit = _settings(llm_provider="baseline")
    assert isinstance(make_llm(explicit), KeywordLLM)
    assert describe(make_llm(explicit), explicit).endswith("not a model; LLM_PROVIDER=baseline)")


def test_openai_from_settings():
    llm = make_llm(
        _settings(
            llm_provider="OpenAI",
            openai_api_key="sk-x",
            openai_model="gpt-test",
            openai_input_usd_per_mtok="2.5",
            openai_output_usd_per_mtok="10",
            llm_timeout_seconds="12",
        )
    )
    assert isinstance(llm, OpenAIProvider) and llm.model == "gpt-test" and not llm.is_baseline
    assert describe(llm, _settings(llm_provider="openai")) == "llm=gpt-test"


def test_ollama_from_settings():
    llm = make_llm(_settings(llm_provider="ollama", ollama_model="llama-test"))
    assert isinstance(llm, OllamaProvider) and llm.model == "llama-test"


@pytest.mark.parametrize(
    "env",
    [
        {"llm_provider": "openai", "openai_model": "gpt-test"},  # no key
        {"llm_provider": "openai", "openai_api_key": "sk-secret-value"},  # no model
        {"llm_provider": "ollama"},  # no model
        {"llm_provider": "claude"},  # the name is "anthropic"
        {"llm_provider": "anthropic", "anthropic_model": "claude-test"},  # no key
        {"llm_provider": "anthropic", "anthropic_api_key": "sk-secret-value"},  # no model
    ],
)
def test_misconfigured_provider_is_an_error_not_a_silent_baseline(env):
    with pytest.raises(LLMConfigError) as err:
        make_llm(_settings(**env))
    assert "sk-secret-value" not in str(err.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENAI_INPUT_USD_PER_MTOK", "cheap"),
        ("OPENAI_OUTPUT_USD_PER_MTOK", "-1"),
        ("LLM_TIMEOUT_SECONDS", "0"),
        ("LLM_TIMEOUT_SECONDS", "soon"),
        ("LLM_TIMEOUT_SECONDS", "inf"),
        ("LLM_TIMEOUT_SECONDS", "nan"),
        ("LLM_TIMEOUT_SECONDS", "1e10"),
        ("LLM_TIMEOUT_SECONDS", "3601"),
    ],
)
def test_bad_numeric_settings_are_rejected(name, value):
    with pytest.raises(ValueError, match=name):
        Settings.from_env({name: value})


def test_settings_repr_never_shows_the_api_key():
    s = _settings(llm_provider="openai", openai_api_key="sk-secret-value")
    assert "sk-secret-value" not in repr(s)


@pytest.mark.parametrize(
    ("env", "named"),
    [
        ({"openai_model": "gpt-secret-model"}, ["OPENAI_MODEL"]),
        ({"anthropic_model": "claude-secret-model"}, ["ANTHROPIC_MODEL"]),
        ({"ollama_model": "llama-secret-model"}, ["OLLAMA_MODEL"]),
        (
            {"openai_model": "gpt-secret-model", "ollama_model": "llama-secret-model"},
            ["OPENAI_MODEL", "OLLAMA_MODEL"],
        ),
        ({"openai_model": "gpt-secret-model", "openai_api_key": "sk-secret-value"}, ["OPENAI_MODEL"]),
        ({"llm_provider": "   ", "ollama_model": "llama-secret-model"}, ["OLLAMA_MODEL"]),
    ],
)
def test_model_set_without_llm_provider_is_an_error_not_the_baseline(env, named):
    with pytest.raises(LLMConfigError) as err:
        make_llm(_settings(**env))
    message = str(err.value)
    assert all(name in message for name in named) and "LLM_PROVIDER" in message
    assert "secret" not in message  # names settings, never their values


@pytest.mark.parametrize(
    "env",
    [
        {"openai_api_key": "sk-x"},
        {"openai_base_url": "http://proxy.test/v1"},
        {"ollama_base_url": "http://ollama.test:11434"},
        {
            "openai_api_key": "sk-x",
            "openai_base_url": "http://proxy.test/v1",
            "ollama_base_url": "http://o:1",
        },
        {"openai_model": "", "ollama_model": ""},
        {"openai_model": "   ", "ollama_model": "\t\n", "llm_provider": "  "},
    ],
)
def test_key_or_url_alone_or_blank_values_mean_the_baseline(env):
    settings = _settings(**env)
    assert isinstance(make_llm(settings), KeywordLLM)
    assert describe(make_llm(settings), settings).endswith("no LLM provider configured)")


def test_explicit_baseline_wins_over_model_settings():
    settings = _settings(llm_provider="baseline", openai_model="gpt-test", ollama_model="llama-test")
    assert isinstance(make_llm(settings), KeywordLLM)


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_whitespace_only_values_count_as_unset(blank):
    s = Settings.from_env(
        {
            "LLM_PROVIDER": blank,
            "OPENAI_API_KEY": blank,
            "OPENAI_MODEL": blank,
            "OPENAI_BASE_URL": blank,
            "OPENAI_INPUT_USD_PER_MTOK": blank,
            "LLM_TIMEOUT_SECONDS": blank,
            "OLLAMA_BASE_URL": blank,
            "OLLAMA_MODEL": blank,
            "DATABASE_URL": blank,
        }
    )
    assert s.llm_provider is s.openai_api_key is s.openai_model is s.openai_base_url is None
    assert s.ollama_model is s.openai_input_usd_per_mtok is s.database_url is None
    assert s.ollama_base_url == "http://localhost:11434" and s.llm_timeout_s == 60.0


def test_env_example_with_blank_values_gives_the_baseline_without_error():
    """`cp .env.example .env` must work: every key it lists, left blank, means the baseline."""
    example = Path(__file__).resolve().parents[2] / ".env.example"
    keys = re.findall(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", example.read_text(), re.MULTILINE)
    # It really is the file with the provider keys, so the test cannot pass on an empty list.
    assert {"LLM_PROVIDER", "OPENAI_MODEL", "OLLAMA_MODEL", "OPENAI_API_KEY"} <= set(keys)

    settings = Settings.from_env(dict.fromkeys(keys, ""))
    llm = make_llm(settings)
    assert isinstance(llm, KeywordLLM)
    assert "no LLM provider configured" in describe(llm, settings)


# --- end to end through the flow ------------------------------------------------------------


@pytest.fixture
def message(session) -> Message:
    m = Message(
        org_id="acme",
        provider="fake",
        provider_id="p-1",
        thread_id="t-1",
        sender="c@example.com",
        subject="Order arrived damaged",
        body="My table arrived damaged.",
        received_at=datetime(2026, 11, 6, 8, tzinfo=UTC),
    )
    session.add(m)
    session.commit()
    return m


def _deps(llm) -> FlowDeps:
    return FlowDeps(llm=llm, kb=StaticKnowledgeBase(), memory=EmptyContactMemory(), sleep=lambda s: None)


def test_openai_flow_audits_model_tokens_cost_and_latency_from_real_responses(session, message):
    stub = OpenAIStub()
    result = triage_message(session, message.id, _deps(_openai(stub)))

    assert result.outcome == "drafted"
    assert [b["response_format"]["json_schema"]["name"] for b in stub.bodies()] == [
        "Classification",
        "Urgency",
        "DraftReply",
    ]
    [draft] = session.scalars(select(DraftRecord))
    assert draft.model == "gpt-test-2026-01-01" and draft.status == "pending"
    calls = list(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")))
    assert len(calls) == 3
    for row in calls:
        assert row.model == "gpt-test-2026-01-01"
        assert row.tokens == 240 and row.payload["input_tokens"] == 200
        assert row.cost_usd == Decimal("0.000900")
        assert row.latency_ms is not None and row.payload["valid"] is True


def test_openai_schema_invalid_reply_goes_to_needs_human(session, message):
    bad = json.dumps({"category": "spam", "confidence": 0.9, "rationale": "x"})
    triage_message(session, message.id, _deps(_openai(OpenAIStub(overrides={"Classification": bad}))))
    assert session.get(Message, message.id).triage_status == "needs_human"
    assert list(session.scalars(select(DraftRecord))) == []


def test_openai_timeout_is_retried_audited_and_ends_with_a_human(engine, session, message):
    def slow(request):
        raise httpx2.ReadTimeout("slow", request=request)

    result = triage_message(session, message.id, _deps(_openai(OpenAIStub(slow))))
    assert result.outcome == "needs_human" and result.draft_id is None
    with new_session(engine) as check:
        assert check.get(Message, message.id).triage_status == "needs_human"
        calls = list(check.scalars(select(AuditLog).where(AuditLog.action == "llm.call")))
        assert len(calls) == 3 and {c.payload["step"] for c in calls} == {"classify"}
        assert all(c.model == "gpt-test" and c.payload["error"] == "APITimeoutError" for c in calls)
        assert all(c.tokens is None and c.cost_usd is None for c in calls)
        assert [c.payload["will_retry"] for c in calls] == [True, True, False]


def test_ollama_flow_drafts_with_zero_cost(session, message):
    def reply(request):
        # Pick the reply by the schema's property names (titles are stripped from the schema).
        props = set(json.loads(request.content)["format"]["properties"])
        content = next(v for v in REPLIES.values() if set(v) == props)
        return httpx.Response(
            200,
            json={
                "model": "llama-test:8b",
                "message": {"content": json.dumps(content)},
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )

    result = triage_message(session, message.id, _deps(_ollama(OllamaStub(reply))))
    assert result.outcome == "drafted"
    calls = list(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")))
    assert {(c.model, c.tokens, c.cost_usd) for c in calls} == {("llama-test:8b", 15, Decimal("0"))}


def test_openai_flow_without_usage_stores_null_tokens_and_cost(session, message):
    def reply(request):
        name = json.loads(request.content)["response_format"]["json_schema"]["name"]
        body = _openai_reply(json.dumps(REPLIES[name]))
        del body["usage"]
        return httpx2.Response(200, json=body)

    assert triage_message(session, message.id, _deps(_openai(OpenAIStub(reply)))).outcome == "drafted"
    calls = list(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")))
    assert len(calls) == 3
    for row in calls:
        assert row.tokens is None and row.cost_usd is None
        assert row.payload["input_tokens"] is None and row.payload["output_tokens"] is None


def test_openai_bounds_output_passes_effort_and_reports_a_rate_limit():
    import json

    from app.llm.base import LLMRateLimited

    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(429, json={"error": {"message": "slow down"}})

    provider = OpenAIProvider(
        api_key="sk-test",
        model="m",
        timeout_s=1,
        reasoning_effort="low",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    with pytest.raises(LLMRateLimited):
        provider.complete(LLMRequest("classify", "s", "p", Classification, max_output_tokens=1024))
    assert len(sent) == 1  # no retry
    assert sent[0]["max_completion_tokens"] == 1024 and sent[0]["reasoning_effort"] == "low"
