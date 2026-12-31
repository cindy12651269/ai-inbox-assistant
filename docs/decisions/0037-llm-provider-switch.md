# ADR 0037: The Claude provider and the provider switch

Date: 2026-12-31 · Status: accepted, built (task 2.12, #27), Claude not run against the API

## Context

`LLM_PROVIDER` already chose `openai`, `ollama` or `baseline`. 2.12 adds Claude behind the same `LLMProvider` interface.

## Decisions

- **The official `anthropic` SDK,** imported by `llm/anthropic_provider.py` only.
- **Settings as for OpenAI.** `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL` are required, with no default model and no fall back. Prices come from settings; unset means cost unknown.
- **Structured output through `output_config.format`** with the same closed schema the other providers get. The flow still validates every reply with Pydantic.
- **Only a finished reply counts.** Text is read only when `stop_reason` is `end_turn` or `stop_sequence`. A refusal, a cut-off at a limit, a failed schema or a new stop reason gives empty text, which fails validation: retried, then a human. It is still billed and audited.
- **`max_tokens` is required by the API:** `LLM_MAX_OUTPUT_TOKENS` when set, else 16,000. Thinking counts toward it on models that think.
- **No SDK retries** (`max_retries=0`), so one call is one audit row and the flow's retries are not multiplied.
- **Errors without the SDK outside its file.** A timeout, a lost connection and a rate limit are raised as `LLMTimeout`, `LLMUnreachable` and `LLMRateLimited`, which `llm/transient.py` maps. Other HTTP errors keep their status and `retry-after`. 503 and 529 pause the worker at once; 500 follows ADR 0029, as for OpenAI.
- **No server-side refusal fallbacks.** Another model would answer and be priced differently; a refusal goes to a human.
- **`llm.call` and `triage.step_reused` rows record the provider,** and reviewers may see it. An OpenAI-compatible server (the demo's Groq) is recorded as `openai`.

## Limits

- Tested with mocked transports only. No request has reached the Claude API, so model support for the schema, `effort` and the error shapes are as documented, not observed.
- `LLM_REASONING_EFFORT` is sent as `effort`; a model that does not take it rejects the call.
- Vision OCR still offers `openai` and `ollama` only.
- Rows written before this change have no provider.
