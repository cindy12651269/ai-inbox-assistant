"""What is recorded about a failed model call (#71): the type, and for an HTTP error its status."""

from __future__ import annotations

import httpx
import openai
import pytest

from app.ocr.errors import ERROR_TEXT_MAX, error_detail


def http_error(status: int, text: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://ollama.test/api/chat")
    return httpx.HTTPStatusError(
        "failed", request=request, response=httpx.Response(status, text=text, request=request)
    )


def test_an_http_error_records_its_status_and_the_providers_words():
    assert error_detail(http_error(404, "model 'qwen3-vl:8b' not found")) == (
        "HTTPStatusError 404: model 'qwen3-vl:8b' not found"
    )


def test_the_provider_message_is_cut_and_masked():
    text = "bad request from jane.doe@example.com, call 415 555 0134. " + "x" * 500
    out = error_detail(http_error(400, text))
    assert out.startswith("HTTPStatusError 400: ")
    assert "jane.doe@" not in out and "555 0134" not in out
    assert len(out) <= len("HTTPStatusError 400: ") + ERROR_TEXT_MAX + 20


def test_an_openai_status_error_records_its_status():
    request = httpx.Request("POST", "https://api.test/v1/chat")
    exc = openai.InternalServerError(
        "upstream overloaded", response=httpx.Response(503, request=request), body=None
    )
    assert error_detail(exc) == "InternalServerError 503: upstream overloaded"


@pytest.mark.parametrize(
    "exc", [RuntimeError("secret text from the document"), ValueError("x"), TimeoutError()]
)
def test_any_other_error_is_the_type_only(exc):
    assert error_detail(exc) == type(exc).__name__


def test_tesseract_backend_passes_the_configured_psm():
    from app.ocr.tesseract import TesseractBackend

    assert TesseractBackend()._config == "--psm 4"
    assert TesseractBackend(psm=6)._config == "--psm 6"
