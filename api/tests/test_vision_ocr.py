"""The vision backend over mocked HTTP: requests, parsing, invalid output, errors and audit."""

from __future__ import annotations

import base64
import json
from decimal import Decimal

import httpx
import httpx2
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

import app.ocr.vision as vision
from app.cli import extract as extract_cli
from app.config import Settings
from app.db.models import Extraction
from app.db.session import make_engine
from app.domain.extraction import MIN_CONFIDENCE
from app.domain.fields import AMBIGUOUS, parse_document
from app.domain.ocr import DocumentUnreadable, OcrUnavailable, Unreadable
from app.llm.base import LLMConfigError, LLMRequest, LLMResponse
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAIProvider
from app.ocr.vision import PageTranscript, VisionBackend, make_vision_backend
from app.services.extraction import extract_document, extract_new
from tests.conftest import new_session
from tests.factories import audit_rows
from tests.test_extraction_service import clean, store
from tests.test_fields import INVOICE

PNG = b"\x89PNG fake page"


def transcript(*lines, uncertain=()):
    return json.dumps({"lines": [{"text": t, "certain": t not in uncertain} for t in lines]})


class FakeVisionLLM:
    """Answers one scripted reply per page; an exception is raised instead."""

    identity = {"provider": "scripted"}
    model, is_baseline = "fake-vl", False

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def complete(self, request):
        self.requests.append(request)
        reply = self.replies[len(self.requests) - 1]
        if isinstance(reply, Exception):
            raise reply
        return LLMResponse(reply, "fake-vl:7b", 2500, 300, Decimal("0.001"))


@pytest.fixture(autouse=True)
def pages(monkeypatch):
    """No poppler: every document has `pages["count"]` blank pages."""
    state = {"count": 1}
    monkeypatch.setattr(vision, "page_images", lambda *args: iter([None] * state["count"]))
    monkeypatch.setattr(vision, "png_bytes", lambda image: PNG)
    return state


def read(*replies):
    calls = []
    result = VisionBackend(FakeVisionLLM(*replies)).read(b"%PDF", "application/pdf", calls.append)
    return result, calls


def fields(*lines, uncertain=()):
    result, _ = read(transcript(*lines, uncertain=uncertain))
    return {f.name: f for f in parse_document(result.pages).fields}


# --- parsing and confidence ---------------------------------------------------------------------------


def test_certain_lines_give_a_validated_extraction(session):
    doc = store(session)
    x = extract_document(
        session, VisionBackend(FakeVisionLLM(transcript(*INVOICE))), org_id="acme", document_id=doc
    )
    assert (x.status, x.issues, x.ocr_engine) == ("validated", [], "vision fake-vl:7b")
    assert {f["confidence"] for f in x.fields} == {vision.CERTAIN}


@pytest.mark.parametrize("n", [n for n, line in enumerate(INVOICE) if n and "Subtotal" not in line])
def test_a_field_on_an_uncertain_line_stays_below_the_threshold(n):
    sure, unsure = fields(*INVOICE), fields(*INVOICE, uncertain={INVOICE[n]})
    changed = [name for name in sure if sure[name].confidence != unsure[name].confidence]
    assert changed and all(unsure[name].confidence == AMBIGUOUS < MIN_CONFIDENCE for name in changed)


def test_a_certain_but_ambiguous_value_is_still_capped():
    assert fields(*INVOICE[:-1], "Total due: USD 1,240")["total"].confidence == AMBIGUOUS


def test_a_tab_marks_a_column_gap():
    result, _ = read(transcript("\tFrom: Acme Ltd\tPage one", "  ", ""))
    ((words,),) = [p.lines for p in result.pages]
    assert [(w.text, w.after_gap) for w in words] == [
        ("From:", False),
        ("Acme", False),
        ("Ltd", False),
        ("Page", True),
        ("one", False),
    ]


def test_every_page_is_one_call(pages):
    pages["count"] = 2
    result, calls = read(transcript("a"), transcript("b"))
    assert [p.number for p in result.pages] == [c.page for c in calls] == [1, 2]


def extracted(session, *lines, uncertain=()):
    backend = VisionBackend(FakeVisionLLM(transcript(*lines, uncertain=uncertain)))
    return extract_document(session, backend, org_id="acme", document_id=store(session))


@pytest.mark.parametrize("n", range(len(INVOICE)))
def test_any_uncertain_line_sends_the_document_to_review(session, n):
    """Also the title and the subtotal, which no field value comes from."""
    x = extracted(session, *INVOICE, uncertain={INVOICE[n]})
    assert x.status == "needs_review"
    assert {"field": "text", "problem": "low_confidence"} in x.issues


def test_an_uncertain_garbled_label_sends_a_quote_to_review(session):
    """Without its "valid until" a quote has `due_date:not_found` too (#71); the doubt is flagged."""
    quote = ("QUOTATION", "From: Acme Supplies", "Quote number: Q-2026-0114", "Quote date: 2026-11-12")
    garbled = "Va1id unti1: 2026-12-12"
    x = extracted(session, *quote, garbled, "Total: GBP 3,850.00", uncertain={garbled})
    assert x.status == "needs_review"
    assert {"field": "text", "problem": "low_confidence"} in x.issues
    assert {"field": "due_date", "problem": "not_found"} in x.issues


def test_a_blank_uncertain_line_is_no_doubt(session):
    assert extracted(session, *INVOICE, " ", uncertain={" "}).status == "validated"


@pytest.mark.parametrize("gap", ["\t", "   ", " \t "])
def test_a_second_column_makes_the_vendor_doubtful(gap):
    lines = [line.replace("Supplies", f"Supplies{gap}Page one") for line in INVOICE]
    assert fields(*lines)["vendor"].confidence == AMBIGUOUS


# --- invalid output -----------------------------------------------------------------------------------

BAD = {
    "empty": "",
    "not json": "Here is the text: secret",
    "cut off": transcript(*INVOICE)[:-20],
    "extra key": '{"lines": [], "total": "secret"}',
    "missing certain": '{"lines": [{"text": "secret"}]}',
    "certain is a string": '{"lines": [{"text": "secret", "certain": "true"}]}',
    "text is a number": '{"lines": [{"text": 5, "certain": true}]}',
    "too many lines": transcript(*["x"] * 401),
    "two lines in one": transcript("From: Acme\nsecret"),
    "NUL, which Postgres refuses": transcript("From: Acme\x00secret"),
    "line too long": transcript("x" * 301),
}


@pytest.mark.parametrize("reply", BAD.values(), ids=BAD.keys())
def test_invalid_output_goes_to_review_and_is_audited(session, reply):
    store(session)
    summary = extract_new(session, VisionBackend(FakeVisionLLM(reply)), org_id="acme")
    assert (summary.needs_review, summary.failed) == (1, 0)
    x = session.scalars(select(Extraction)).one()
    assert x.issues == [{"field": "document", "problem": "invalid_model_output"}]
    assert all(f["value"] is None for f in x.fields)
    (row,) = audit_rows(session, "llm.call")
    assert (row.model, row.tokens, row.cost_usd) == ("fake-vl:7b", 2800, Decimal("0.001"))
    assert row.payload["valid"] is False and row.payload["error"] == "invalid_model_output"
    assert "secret" not in str([a.payload for a in audit_rows(session)])


def test_the_validation_error_is_not_chained():
    """It quotes the document, and a traceback would print it."""
    with pytest.raises(DocumentUnreadable) as info:
        read(BAD["extra key"])
    assert info.value.__cause__ is None and info.value.__context__ is None


# --- audit --------------------------------------------------------------------------------------------


def test_audit_has_the_call_but_no_document_text(session):
    doc = store(session)
    backend = VisionBackend(FakeVisionLLM(transcript(*INVOICE)))
    extract_document(session, backend, org_id="acme", document_id=doc)
    (row,) = audit_rows(session, "llm.call")
    assert (row.model, row.tokens, row.cost_usd) == ("fake-vl:7b", 2800, Decimal("0.001"))
    assert row.latency_ms is not None and row.entity == f"document:{doc}"
    assert row.payload == {
        "org_id": "acme",
        "provider": "scripted",
        "step": "vision_ocr",
        "page": 1,
        "valid": True,
        "input_tokens": 2500,
        "output_tokens": 300,
    }
    everything = " ".join(str(a.payload) for a in audit_rows(session))
    for value in ("Acme", "INV-2026-1107", "1240", "1,240", "2026-11-09"):
        assert value not in everything


def test_a_billed_page_is_audited_when_the_next_page_fails(session, pages):
    pages["count"] = 2
    store(session)
    llm = FakeVisionLLM(transcript("secret"), RuntimeError("secret"))
    assert extract_new(session, VisionBackend(llm), org_id="acme").failed == 1
    assert session.scalars(select(Extraction)).all() == []
    rows = sorted(audit_rows(session, "llm.call"), key=lambda r: r.payload["page"])
    assert [(r.payload["page"], r.payload["valid"], r.tokens) for r in rows] == [
        (1, True, 2800),
        (2, False, None),
    ]
    assert rows[1].payload["error"] == "RuntimeError" and rows[1].cost_usd is None
    assert "secret" not in str([a.payload for a in audit_rows(session)])


def test_each_call_is_committed_before_the_next_page(engine, session, pages):
    """A killed process must not lose the record of the pages already read."""
    pages["count"] = 2
    doc, seen = store(session), []

    class Looks(FakeVisionLLM):
        def complete(self, request):
            with new_session(engine) as other:
                seen.append((len(audit_rows(other, "llm.call")), session.in_transaction()))
            return super().complete(request)

    backend = VisionBackend(Looks(transcript(*INVOICE), transcript()))
    extract_document(session, backend, org_id="acme", document_id=doc)
    assert seen == [(0, False), (1, False)]


def test_an_interrupted_call_is_audited(session):
    doc = store(session)

    class Interrupted(FakeVisionLLM):
        def complete(self, request):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        extract_document(session, VisionBackend(Interrupted()), org_id="acme", document_id=doc)
    assert [r.payload["error"] for r in audit_rows(session, "llm.call")] == ["KeyboardInterrupt"]


def test_a_database_error_never_prints_parameters():
    with pytest.raises(OperationalError) as info, make_engine("sqlite://").connect() as conn:
        conn.execute(text("INSERT INTO missing VALUES (:v)"), {"v": "secret"})
    assert "secret" not in str(info.value)


def test_the_call_is_audited_when_another_run_wins(engine, session):
    doc = store(session)

    class Rival(FakeVisionLLM):
        def complete(self, request):
            with new_session(engine) as other:
                assert extract_document(other, clean(), org_id="acme", document_id=doc)
            return super().complete(request)

    backend = VisionBackend(Rival(transcript(*INVOICE)))
    assert extract_document(session, backend, org_id="acme", document_id=doc) is None
    assert len(audit_rows(session, "llm.call")) == 1


# --- providers ----------------------------------------------------------------------------------------


def ollama(handler):
    return VisionBackend(
        OllamaProvider(
            base_url="http://ollama.test", model="vl", timeout_s=5, transport=httpx.MockTransport(handler)
        )
    )


def openai(handler):
    return VisionBackend(
        OpenAIProvider(
            api_key="sk-test",
            model="gpt-test",
            timeout_s=5,
            input_usd_per_mtok=Decimal("2"),
            output_usd_per_mtok=Decimal("10"),
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
    )


def test_ollama_request_carries_the_image_and_a_large_enough_context():
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "vl:7b", "message": {"content": transcript("a")}})

    result = ollama(reply).read(b"", "application/pdf")
    assert result.engine == "vision vl:7b"
    [body] = seen
    assert body["messages"][1]["images"] == [base64.b64encode(PNG).decode()]
    assert body["options"] == {"temperature": 0, "num_ctx": 16384, "num_predict": vision.MAX_OUTPUT_TOKENS}
    assert set(body["format"]["properties"]) == {"lines"}
    assert body["think"] is False  # top level, not in options


def test_ollama_request_without_a_think_setting_sends_none():
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "{}"}})

    provider = OllamaProvider(
        base_url="http://x", model="m", timeout_s=5, transport=httpx.MockTransport(reply)
    )
    provider.complete(LLMRequest("classify", "s", "p", PageTranscript))
    assert "think" not in seen[0]


def test_openai_request_carries_the_image_and_the_cost_is_known():
    seen, calls = [], []

    def reply(request):
        seen.append(json.loads(request.content))
        message = {"role": "assistant", "content": transcript("a")}
        return httpx2.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-test-1",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
            },
        )

    openai(reply).read(b"", "application/pdf", calls.append)
    [body] = seen
    prompt, image = body["messages"][1]["content"]
    assert prompt == {"type": "text", "text": vision.PROMPT}
    assert image["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert body["max_completion_tokens"] == vision.MAX_OUTPUT_TOKENS
    assert body["response_format"]["json_schema"]["strict"] is True
    assert calls[0].cost_usd == Decimal("0.003") and calls[0].total_tokens == 1100


def test_text_only_requests_are_unchanged():
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "{}"}})

    provider = OllamaProvider(
        base_url="http://o.test", model="m", timeout_s=5, transport=httpx.MockTransport(reply)
    )
    provider.complete(LLMRequest("classify", "s", "p", PageTranscript))
    assert seen[0]["options"] == {"temperature": 0}
    assert seen[0]["messages"][1] == {"role": "user", "content": "p"}


def raising(module, name):
    def handler(request):
        raise getattr(module, name)("x", request=request)

    return handler


def status(module, code):
    return lambda request: module.Response(code, json={"error": {"message": "secret"}})


@pytest.mark.parametrize(
    "backend",
    [
        ollama(raising(httpx, "ConnectError")),
        ollama(raising(httpx, "ConnectTimeout")),
        ollama(status(httpx, 404)),
        openai(raising(httpx2, "ConnectError")),
        openai(raising(httpx2, "ConnectTimeout")),
        openai(status(httpx2, 401)),
        openai(status(httpx2, 403)),
        openai(status(httpx2, 404)),
    ],
)
def test_no_server_model_or_access_means_unavailable(backend):
    calls = []
    with pytest.raises(OcrUnavailable) as info:
        backend.read(b"", "application/pdf", calls.append)
    assert "secret" not in str(info.value)
    assert [(c.valid, c.total_tokens, c.cost_usd) for c in calls] == [(False, None, None)]


@pytest.mark.parametrize(
    "backend", [ollama(raising(httpx, "ReadTimeout")), openai(raising(httpx2, "ReadTimeout"))]
)
def test_a_timeout_sends_the_document_to_a_human(backend):
    with pytest.raises(DocumentUnreadable) as info:
        backend.read(b"", "application/pdf")
    assert info.value.code is Unreadable.TIMEOUT


@pytest.mark.parametrize("backend", [ollama(status(httpx, 500)), openai(status(httpx2, 429))])
def test_a_server_error_is_retried_by_the_next_run(session, backend):
    store(session)
    assert extract_new(session, backend, org_id="acme").failed == 1
    assert session.scalars(select(Extraction)).all() == []


# --- settings -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "named"),
    [
        ({}, "LLM_PROVIDER"),
        ({"LLM_PROVIDER": "baseline"}, "LLM_PROVIDER"),
        ({"LLM_PROVIDER": "ollama", "OLLAMA_MODEL": "text-only"}, "OLLAMA_VISION_MODEL"),
        ({"LLM_PROVIDER": "openai"}, "OPENAI_API_KEY"),
    ],
)
def test_missing_settings_are_an_error_with_no_default(env, named, monkeypatch):
    with pytest.raises(LLMConfigError, match=named):
        make_vision_backend(Settings.from_env(env))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match=named):
        extract_cli.main(["--backend", "vision"])


def test_backend_from_settings():
    env = {"LLM_PROVIDER": "ollama", "OLLAMA_VISION_MODEL": "vl:7b"}
    assert make_vision_backend(Settings.from_env(env)).name == "vision vl:7b"
    env = {"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "sk-x", "OPENAI_MODEL": "gpt-x"}
    assert make_vision_backend(Settings.from_env(env)).name == "vision gpt-x"
