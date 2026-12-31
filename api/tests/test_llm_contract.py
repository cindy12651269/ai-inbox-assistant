"""One contract for every LLM provider, over mocked HTTP: no request ever leaves the process.

The Claude provider is tested with these mocks only; it has never been run against the API.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import httpx2
import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditLog, Message
from app.domain.audit_view import details
from app.domain.triage import Classification
from app.flow.state import FlowDeps
from app.llm.anthropic_provider import DEFAULT_MAX_TOKENS, AnthropicProvider
from app.llm.base import LLMRateLimited, LLMRequest, LLMTimeout, LLMUnreachable
from app.llm.factory import make_llm
from app.llm.keyword import KeywordLLM
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAIProvider
from app.llm.schema import provider_schema
from app.llm.transient import is_provider_wide, is_transient, retry_after_s
from app.retrieval.stub import EmptyContactMemory
from app.services.triage import triage_message
from tests.stubs import StaticKnowledgeBase

CLASSIFY = {"category": "complaint", "confidence": 0.9, "rationale": "damaged"}
PRICES = {"input_usd_per_mtok": Decimal("2"), "output_usd_per_mtok": Decimal("10")}


def _request(**kwargs) -> LLMRequest:
    return LLMRequest(
        "classify", "system text", "## Email\nMy table arrived damaged.", Classification, **kwargs
    )


def _claude_reply(text=None, *, stop_reason="end_turn", content=None, usage=(200, 40)):
    reply = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test-1",
        "content": content
        if content is not None
        else [{"type": "text", "text": text or json.dumps(CLASSIFY)}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
    }
    if usage:
        reply["usage"] = {"input_tokens": usage[0], "output_tokens": usage[1]}
    return reply


class Stub:
    """A mock transport that keeps the requests."""

    def __init__(self, handler):
        self.requests = []
        self.handler = handler

    def __call__(self, request):
        self.requests.append(request)
        return self.handler(request)

    def body(self):
        [request] = self.requests
        return json.loads(request.content)


def _claude(stub, **kwargs) -> AnthropicProvider:
    return AnthropicProvider(
        api_key="sk-test",
        model="claude-test",
        timeout_s=5,
        http_client=httpx2.Client(transport=httpx2.MockTransport(stub)),
        **{**PRICES, **kwargs},
    )


def _openai(handler=None):
    reply = {
        "id": "c",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-test-1",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(CLASSIFY)},
            }
        ],
        "usage": {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
    }
    stub = Stub(handler or (lambda r: httpx2.Response(200, json=reply)))
    client = httpx2.Client(transport=httpx2.MockTransport(stub))
    return OpenAIProvider(api_key="sk-test", model="gpt-test", timeout_s=5, http_client=client, **PRICES)


def _ollama():
    reply = {
        "model": "llama-test-1",
        "message": {"content": json.dumps(CLASSIFY)},
        "prompt_eval_count": 200,
        "eval_count": 40,
    }
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=reply))
    return OllamaProvider(base_url="http://ollama.test", model="llama-test", timeout_s=5, transport=transport)


PROVIDERS = {
    "openai": _openai,
    "anthropic": lambda: _claude(Stub(lambda r: httpx2.Response(200, json=_claude_reply()))),
    "ollama": _ollama,
    "baseline": KeywordLLM,
}


@pytest.mark.parametrize("name", PROVIDERS)
def test_every_provider_answers_with_schema_valid_text_and_usage(name):
    llm = PROVIDERS[name]()
    response = llm.complete(_request())

    assert Classification.model_validate_json(response.text).category == "complaint"
    assert response.model and response.total_tokens > 0 and response.cost_usd is not None
    assert llm.identity["provider"] == name


@pytest.mark.parametrize("name", PROVIDERS)
def test_every_provider_leaves_provider_and_model_in_the_audit_trail(name, session):
    message = Message(
        org_id="acme",
        provider="fake",
        provider_id="p-1",
        thread_id="t-1",
        sender="c@example.com",
        subject="Order arrived damaged",
        body="My table arrived damaged.",
        received_at=datetime(2026, 11, 6, 8, tzinfo=UTC),
    )
    session.add(message)
    session.commit()
    llm = PROVIDERS[name]()
    deps = FlowDeps(llm=llm, kb=StaticKnowledgeBase(), memory=EmptyContactMemory(), sleep=lambda s: None)

    # The mocks answer every step with a classification, so the flow stops at urgency: enough here.
    triage_message(session, message.id, deps)

    rows = list(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")))
    assert rows
    for row in rows:
        assert row.model and row.payload["provider"] == name
        assert details(row.action, row.payload)["provider"] == name


# --- Claude ---------------------------------------------------------------------------------


def test_claude_sends_the_schema_the_prompts_and_the_cap():
    stub = Stub(lambda r: httpx2.Response(200, json=_claude_reply()))
    response = _claude(stub).complete(_request(max_output_tokens=1024))

    [request] = stub.requests
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = stub.body()
    assert body["model"] == "claude-test" and body["max_tokens"] == 1024
    assert body["system"] == "system text"
    assert body["messages"] == [{"role": "user", "content": "## Email\nMy table arrived damaged."}]
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": provider_schema(Classification)}
    }
    assert (response.model, response.input_tokens, response.output_tokens) == ("claude-test-1", 200, 40)
    assert response.cost_usd == Decimal("0.0008")  # 200 * 2 / 1M + 40 * 10 / 1M


def test_claude_default_cap_effort_and_images():
    stub = Stub(lambda r: httpx2.Response(200, json=_claude_reply()))
    _claude(stub, reasoning_effort="low").complete(_request(images=(b"png",)))

    body = stub.body()
    assert body["max_tokens"] == DEFAULT_MAX_TOKENS and body["output_config"]["effort"] == "low"
    [image, text] = body["messages"][0]["content"]
    assert image["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(b"png").decode(),
    }
    assert text["type"] == "text"


@pytest.mark.parametrize(
    "stop_reason",
    ["refusal", "max_tokens", "model_context_window_exceeded", "schema_enforcement_failed", "something_new"],
)
def test_claude_reply_that_did_not_finish_is_invalid_even_if_it_parses(stop_reason):
    stub = Stub(lambda r: httpx2.Response(200, json=_claude_reply(stop_reason=stop_reason)))
    response = _claude(stub).complete(_request())

    assert response.text == ""
    assert response.total_tokens == 240 and response.cost_usd is not None  # still billed


def test_claude_reads_only_the_text_blocks():
    content = [
        {"type": "thinking", "thinking": "", "signature": "s"},
        {"type": "text", "text": json.dumps(CLASSIFY)},
    ]
    stub = Stub(lambda r: httpx2.Response(200, json=_claude_reply(content=content)))
    assert json.loads(_claude(stub).complete(_request()).text) == CLASSIFY


def test_claude_cost_is_unknown_without_prices_or_usage():
    with_usage = Stub(lambda r: httpx2.Response(200, json=_claude_reply()))
    no_usage = Stub(lambda r: httpx2.Response(200, json=_claude_reply(usage=None)))
    unpriced = _claude(with_usage, input_usd_per_mtok=None, output_usd_per_mtok=None)

    assert unpriced.complete(_request()).cost_usd is None
    response = _claude(no_usage).complete(_request())
    assert (response.total_tokens, response.cost_usd) == (None, None)


def _fails_with(error):
    def handler(request):
        raise error("boom", request=request)

    return handler


def _status(code, headers=None):
    body = {"type": "error", "error": {"type": "api_error", "message": "no"}}
    return lambda r: httpx2.Response(code, json=body, headers=headers or {})


@pytest.mark.parametrize(
    ("handler", "raised", "transient", "provider_wide"),
    [
        (_fails_with(httpx2.ReadTimeout), LLMTimeout, True, False),
        (_fails_with(httpx2.ConnectError), LLMUnreachable, True, True),
        (_status(429, {"retry-after": "7"}), LLMRateLimited, False, True),
        (_status(500), Exception, False, False),  # as for OpenAI: one message may cause it (ADR 0029)
        (_status(503, {"retry-after": "7"}), Exception, False, True),
        (_status(529, {"retry-after": "7"}), Exception, False, True),
    ],
)
def test_claude_errors_are_mapped_and_never_retried_by_the_sdk(handler, raised, transient, provider_wide):
    stub = Stub(handler)
    with pytest.raises(raised) as error:
        _claude(stub).complete(_request())

    assert len(stub.requests) == 1
    assert (is_transient(error.value), is_provider_wide(error.value)) == (transient, provider_wide)


@pytest.mark.parametrize("code", [429, 503, 529])
def test_claude_retry_after_reaches_the_worker(code):
    with pytest.raises(Exception) as error:
        _claude(Stub(_status(code, {"retry-after": "7"}))).complete(_request())
    assert retry_after_s(error.value) == 7


def test_claude_from_settings():
    env = {
        "LLM_PROVIDER": "anthropic",
        "ANTHROPIC_API_KEY": "sk-secret-value",
        "ANTHROPIC_MODEL": "claude-test",
        "ANTHROPIC_BASE_URL": "http://proxy.test",
    }
    settings = Settings.from_env(env)
    llm = make_llm(settings)

    assert isinstance(llm, AnthropicProvider) and llm.model == "claude-test"
    assert llm.identity["base_url"] == "http://proxy.test"
    assert "sk-secret-value" not in repr(settings)
