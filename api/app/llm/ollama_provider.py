"""Ollama provider (local or self-hosted) using `/api/chat` with a JSON-schema `format`."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Any

import httpx

from app.llm.base import LLMRequest, LLMResponse
from app.llm.schema import provider_schema

# One page image is about 2,500 tokens. Ollama's default context may be smaller than image + reply,
# and what does not fit is dropped without an error.
_IMAGE_CONTEXT_TOKENS = 16_384
_TEMPERATURE = 0


class OllamaProvider:
    is_baseline = False

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,  # tests pass a mock transport
    ) -> None:
        self.model = model
        # Every fixed request setting that can change an answer: a change makes a new step key.
        self.identity = {"provider": "ollama", "base_url": base_url, "temperature": str(_TEMPERATURE)}
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    def complete(self, request: LLMRequest) -> LLMResponse:
        options: dict[str, Any] = {"temperature": _TEMPERATURE}
        user: dict[str, Any] = {"role": "user", "content": request.prompt}
        if request.images:
            options["num_ctx"] = _IMAGE_CONTEXT_TOKENS
            user["images"] = [base64.b64encode(i).decode() for i in request.images]
        if request.max_output_tokens is not None:
            options["num_predict"] = request.max_output_tokens
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "format": provider_schema(request.schema),
            "options": options,
            "messages": [
                {"role": "system", "content": request.system},
                user,
            ],
        }
        if request.think is not None:
            payload["think"] = request.think  # top level, not in options; a model with no thinking ignores it
        response = self._client.post("/api/chat", json=payload)
        response.raise_for_status()
        body = response.json()
        return LLMResponse(
            text=(body.get("message") or {}).get("content") or "",
            model=body.get("model") or self.model,
            input_tokens=_count(body.get("prompt_eval_count")),
            output_tokens=_count(body.get("eval_count")),
            cost_usd=Decimal("0"),  # runs on your own hardware: no per-token charge
        )


def _count(value: object) -> int | None:
    """A token count Ollama reported, or None (unknown) when it is missing. A real 0 stays 0."""
    return None if value is None else int(value)
