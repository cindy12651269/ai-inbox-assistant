"""Ollama provider (local or self-hosted) using `/api/chat` with a JSON-schema `format`."""

from __future__ import annotations

from decimal import Decimal

import httpx

from app.llm.base import LLMRequest, LLMResponse
from app.llm.schema import provider_schema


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
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    def complete(self, request: LLMRequest) -> LLMResponse:
        response = self._client.post(
            "/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "format": provider_schema(request.schema),
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.prompt},
                ],
            },
        )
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
