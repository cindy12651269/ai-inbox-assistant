"""Claude provider: the Messages API with a JSON-schema structured output (ADR 0037)."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Any

from anthropic import Anthropic, APIConnectionError, APITimeoutError, RateLimitError

from app.llm.base import LLMRateLimited, LLMRequest, LLMResponse, LLMTimeout, LLMUnreachable
from app.llm.schema import provider_schema

DEFAULT_BASE_URL = "https://api.anthropic.com"
# The API requires `max_tokens`. Used when no cap is set; thinking counts toward it on models that think.
DEFAULT_MAX_TOKENS = 16_000
# Any other stop reason (a refusal, a reply cut off at a limit, a schema the reply does not match,
# or one added later) makes the reply invalid, whatever text came with it.
_COMPLETE = frozenset({"end_turn", "stop_sequence"})
_PER_MTOK = Decimal(1_000_000)


class AnthropicProvider:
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
        reasoning_effort: str | None = None,  # sent as `effort`; only for models that take it
        http_client: Any = None,  # tests pass an httpx2 client with a mock transport
    ) -> None:
        self.model = model
        base_url = base_url or DEFAULT_BASE_URL
        # Every request setting that can change an answer: a change makes a new step key.
        self.identity = {
            "provider": "anthropic",
            "base_url": base_url,
            "reasoning_effort": reasoning_effort,
            "default_max_tokens": str(DEFAULT_MAX_TOKENS),
        }
        self._reasoning_effort = reasoning_effort
        self._prices = (input_usd_per_mtok, output_usd_per_mtok)
        # max_retries=0: the SDK would otherwise repeat failed calls silently, outside the audit
        # trail. The key is passed explicitly, so no other credential on the machine is used.
        self._client = Anthropic(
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

    def complete(self, request: LLMRequest) -> LLMResponse:
        content: Any = request.prompt
        if request.images:
            content = [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(image).decode(),
                    },
                }
                for image in request.images
            ] + [{"type": "text", "text": request.prompt}]
        output: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": provider_schema(request.schema)}
        }
        if self._reasoning_effort is not None:
            output["effort"] = self._reasoning_effort
        try:
            message = self._client.messages.create(
                model=self.model,
                max_tokens=request.max_output_tokens or DEFAULT_MAX_TOKENS,
                system=request.system,
                messages=[{"role": "user", "content": content}],
                output_config=output,
            )
        except RateLimitError as exc:
            raise LLMRateLimited("the model provider's rate limit was reached") from exc
        except APITimeoutError as exc:  # a subclass of APIConnectionError, so it comes first
            raise LLMTimeout("the model provider did not answer in time") from exc
        except APIConnectionError as exc:
            raise LLMUnreachable("no connection to the model provider") from exc
        text = ""
        if message.stop_reason in _COMPLETE:
            text = "".join(block.text for block in message.content if block.type == "text")
        usage = message.usage
        input_tokens = getattr(usage, "input_tokens", None)
        output_tokens = getattr(usage, "output_tokens", None)
        return LLMResponse(
            text=text,
            model=message.model or self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=self._cost(input_tokens, output_tokens),
        )
