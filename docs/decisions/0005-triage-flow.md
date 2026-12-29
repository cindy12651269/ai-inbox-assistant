# 0005 — Triage flow: validated outputs, buffered audit, pause as a pending draft

- **Status:** Accepted; amended by [ADR 0006](0006-triage-hardening.md) (claim before triage, explicit provider, null usage when unknown, wider guardrail)
- **Date:** 2026-12-07, task 1.4 (#8), PR #53

> **2026-12-30:** there is no LangGraph checkpointer; the pause stays the pending draft, and a node's valid model output is now stored as it is made ([ADR 0030](0030-step-cache.md)).

## Context

Task 1.4 turns a stored message into a pending draft: classify → urgency → retrieve memory + KB → draft → guardrail → human review. Four requirements shape the design:

- Model output must be schema-validated, and invalid output must never reach the draft step.
- Every LLM call writes an audit row, even when a later step fails.
- Nothing may be auto-sent while a draft carries commitments, amounts or sensitive data.
- Tests run with no network.

The real KB (1.7), contact memory (1.8), retries (1.11), the rest of the provider switch (2.12: Claude, Azure OpenAI) and Postgres checkpoints (2.6) come later.

## Decision

- **Outputs are validated text.** `LLMProvider.complete()` returns raw text and usage. Providers receive the Pydantic schema and pass it to the model as a structured-output constraint (see below), but the flow never trusts that. The flow parses it with strict Pydantic models in `app/domain/triage.py` (`extra="forbid"`, enums, bounds). A response that fails validation sends the run to a `needs_human` node, sets `messages.triage_status = needs_human`, and creates no draft. The audit row records only the field locations and error types, never the model's text.
- **Nodes do no database I/O.** Graph nodes collect audit entries in an `AuditBuffer`. `services/triage.py` writes the draft, the message status and every buffered entry in one transaction. If the run raises, it rolls back, writes the buffered `llm.call` rows plus a `triage.failed` row, and re-raises. The message stays `new` for the next run, using the same protected cleanup pattern as ingest.
- **The pause is a pending draft.** `human_review` ends the run, and the service persists a `drafts` row with status `pending`. The review API (1.5) resumes from there. LangGraph `interrupt()` with an in-memory checkpointer would not survive a restart, so durable checkpoints wait for 2.6.
- **Guardrail is a pure rule set** (`app/domain/guardrail.py`). It flags commitments (promise phrases, plus any date, time or weekday), amounts (any digit at all, plus spelled-out amounts with a currency or percent), sensitive data (anything `pii.mask` would change, plus credential and financial words), citations of passages that were not retrieved, and drafts that cite nothing although passages were retrieved. Flags and reasons are stored on the draft for the reviewer. `auto_send_allowed` is true only with no flags. Nothing auto-sends yet; this field is what a future audited auto-send rule must check.
- **Citations are checked.** A draft lists `cited_passage_ids`. Only ids that were actually retrieved are stored as citations, with their source. Any other id raises the `unknown_citation` flag; citing none of the retrieved passages raises `no_citation`.
- **Real providers behind `LLMProvider`, chosen by `LLM_PROVIDER`.**
  - `openai`: Chat Completions with `response_format` `json_schema`, `strict: true`. Needs `OPENAI_API_KEY` and `OPENAI_MODEL`; there is no default model name, so nothing goes stale.
  - `ollama`: `/api/chat` with the schema as `format` and temperature 0. Needs `OLLAMA_MODEL`.
  - unset or `baseline`: `KeywordLLM` (`keyword-baseline-v1`), an **offline keyword baseline, not a model**. Docs and CLI output label it that way.
  - A selected provider with missing settings raises `LLMConfigError` (naming the settings, never their values). It never falls back to the baseline, which would quietly produce non-model drafts.
- **Structured-output schema** (`app/llm/schema.py`). Strict modes want a closed, self-contained schema, so `$ref`s are inlined, every property is required, `additionalProperties` is false, and validation keywords some providers reject (lengths, bounds, item counts) are dropped. The flow still validates the reply against the full Pydantic model, so this only loosens the hint, never the check.
- **Usage comes from the response.** The audited model is the one the provider reports (for OpenAI, the exact snapshot). Tokens are `prompt_tokens`/`completion_tokens` (OpenAI) or `prompt_eval_count`/`eval_count` (Ollama), and latency is wall-clock time around the call. OpenAI cost is tokens × `OPENAI_INPUT_USD_PER_MTOK` / `OPENAI_OUTPUT_USD_PER_MTOK`. Prices change, so they are settings, not code, and without them cost is stored as null (unknown), never as a made-up zero. Ollama cost is 0.
- **No hidden retries.** The OpenAI SDK retries timeouts twice by default; that is switched off (`max_retries=0`), and the Ollama client does not retry. Each billed call therefore has exactly one `llm.call` row. Retry-once-then-human is task 1.11 (#15), kept out of this PR by decision: SPEC defines it there and #8 lists it as out of scope.
- **Tests cannot reach a provider.** Provider tests run the real SDK and HTTP code against mock transports (`httpx2.MockTransport` for the OpenAI SDK, `httpx.MockTransport` for Ollama). An autouse fixture clears LLM environment variables and makes every socket connection fail.
- **Retrieval** is behind `KnowledgeBase` and `ContactMemory` protocols, with stubs (`StaticKnowledgeBase`, `EmptyContactMemory`) until 1.7 and 1.8.
- **Idempotent.** Only `new` messages are triaged. `drafts.message_id` is unique, so a rerun or a race never creates a second draft.
- `seed_demo` and `fetch` triage new messages by default (`--no-triage` to skip), so a new email reaches "pending draft" with no manual step.

## Consequences

- Swapping in a real model, the real KB or the real memory does not touch the graph.
- The email body goes to the model unmasked, because drafting needs it; only audit payloads are masked. Data is synthetic (ADR 0004). A real deployment would need a data-processing agreement with the provider.
- The keyword baseline reaches 15/15 on the seed inbox only because its keywords were written against those emails. It is a smoke test and an eval baseline, not an accuracy claim, and not a model result.
- The OpenAI and Ollama adapters are verified against mocked HTTP only; no real API call has been made from this repo yet. The first real run (eval, 1.10) may show schema keywords a provider rejects.
- This covers part of SPEC 2.12 (provider switch). What remains there is the Claude adapter and the optional Azure OpenAI one.
- The guardrail errs towards false positives: a needless flag costs a review, a missed one could send an unapproved promise. Three review rounds kept finding new ways to write a price or total ("the total was 315", "1.250,00", "1.5k"), so any digit now counts as a possible amount instead of a growing phrase list. Most drafts that mention a number therefore need review. Reasons echo only promise phrases and currency amounts, never dates or bare numbers, because a date can be a date of birth.
- `llm.call` rows survive a failed run, but if the database itself is down the `triage.failed` write fails too. The original error is still raised, with the cleanup failure attached.
