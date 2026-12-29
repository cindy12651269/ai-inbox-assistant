"""OpenAI chat-completions provider with JSON-schema structured outputs."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Any

from openai import OpenAI, RateLimitError

from app.llm.base import LLMRateLimited, LLMRequest, LLMResponse
from app.llm.schema import provider_schema

_PER_MTOK = Decimal(1_000_000)
_STRICT_SCHEMA = True


class OpenAIProvider:
    is_baseline = False

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_s: float,
        base_url: str | None = None,
        input_usd_per_mtok: Decimal | None = None,
        output_usd_per_mtok: Decimal | None = None,
        reasoning_effort: str | None = None,  # only for reasoning models that take it
        http_client: Any = None,  # tests pass an httpx2 client with a mock transport
    ) -> None:
        self.model = model
        # Every request setting that can change an answer: a change makes a new step key.
        self.identity = {
            "provider": "openai",
            "base_url": base_url,
            "reasoning_effort": reasoning_effort,
            "strict_schema": str(_STRICT_SCHEMA),
        }
        self._reasoning_effort = reasoning_effort
        self._prices = (input_usd_per_mtok, output_usd_per_mtok)
        # max_retries=0: the SDK would otherwise repeat timed-out calls silently, outside the
        # audit trail. Retrying is the flow's decision (task 1.11).
        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_s,
            max_retries=0,
            http_client=http_client,
        )

    def _cost(self, input_tokens: int | None, output_tokens: int | None) -> Decimal | None:
        price_in, price_out = self._prices
        if price_in is None or price_out is None or input_tokens is None or output_tokens is None:
            return None
        return (price_in * input_tokens + price_out * output_tokens) / _PER_MTOK

    def _create(self, request: LLMRequest, content: Any, limit: dict[str, Any]) -> Any:
        return self._client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": request.system},
                {"role": "user", "content": content},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema.__name__,
                    "schema": provider_schema(request.schema),
                    "strict": _STRICT_SCHEMA,
                },
            },
            **limit,
        )

    def complete(self, request: LLMRequest) -> LLMResponse:
        content: Any = request.prompt
        if request.images:
            urls = ["data:image/png;base64," + base64.b64encode(i).decode() for i in request.images]
            content = [{"type": "text", "text": request.prompt}] + [
                {"type": "image_url", "image_url": {"url": url, "detail": "high"}} for url in urls
            ]
        limit: dict[str, Any] = {}
        if request.max_output_tokens is not None:
            limit["max_completion_tokens"] = request.max_output_tokens
        if self._reasoning_effort is not None:
            limit["reasoning_effort"] = self._reasoning_effort
        try:
            completion = self._create(request, content, limit)
        except RateLimitError as exc:
            raise LLMRateLimited("the model provider's rate limit was reached") from exc
        message = completion.choices[0].message
        usage = completion.usage
        # No usage (some OpenAI-compatible servers omit it): tokens and cost are unknown, not 0.
        input_tokens = usage.prompt_tokens if usage else None
        output_tokens = usage.completion_tokens if usage else None
        return LLMResponse(
            # A refusal has no content: the empty text fails validation and goes to a human.
            text=message.content or "",
            model=completion.model or self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=self._cost(input_tokens, output_tokens),
        )
