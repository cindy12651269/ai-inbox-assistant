# 0005 — Triage flow: validated outputs, buffered audit, pause as a pending draft

- **Status:** Accepted
- **Date:** 2026-12-07, task 1.4 (#8)

## Context

Task 1.4 turns a stored message into a pending draft: classify → urgency → retrieve memory + KB → draft → guardrail → human review. Four requirements shape the design:

- Model output must be schema-validated, and invalid output must never reach the draft step.
- Every LLM call writes an audit row, even when a later step fails.
- Nothing may be auto-sent while a draft carries commitments, amounts or sensitive data.
- Tests run with no network.

The real KB (1.7), contact memory (1.8), retries (1.11), provider switch (2.12) and Postgres checkpoints (2.6) come later.

## Decision

- **Outputs are validated text.** `LLMClient.complete()` returns raw text and usage. The flow parses it with strict Pydantic models in `app/domain/triage.py` (`extra="forbid"`, enums, bounds). A response that fails validation sends the run to a `needs_human` node, sets `messages.triage_status = needs_human`, and creates no draft. The audit row records only the field locations and error types, never the model's text.
- **Nodes do no database I/O.** Graph nodes collect audit entries in an `AuditBuffer`. `services/triage.py` writes the draft, the message status and every buffered entry in one transaction. If the run raises, it rolls back, writes the buffered `llm.call` rows plus a `triage.failed` row, and re-raises. The message stays `new` for the next run, using the same protected cleanup pattern as ingest.
- **The pause is a pending draft.** `human_review` ends the run, and the service persists a `drafts` row with status `pending`. The review API (1.5) resumes from there. LangGraph `interrupt()` with an in-memory checkpointer would not survive a restart, so durable checkpoints wait for 2.6.
- **Guardrail is a pure rule set** (`app/domain/guardrail.py`). It flags commitments, amounts, sensitive data (anything `pii.mask` would change, plus credential and financial words), and citations of passages that were not retrieved. Flags and reasons are stored on the draft for the reviewer. `auto_send_allowed` is true only with no flags. Nothing auto-sends yet; this field is what a future audited auto-send rule must check.
- **Citations are checked.** A draft lists `cited_passage_ids`. Only ids that were actually retrieved are stored as citations, with their source. Any other id raises the `unknown_citation` flag.
- **Offline default model.** `KeywordLLM` (`keyword-baseline-v1`) answers in the same JSON with keyword rules, at zero cost. Retrieval is behind `KnowledgeBase` and `ContactMemory` protocols, with stubs (`StaticKnowledgeBase`, `EmptyContactMemory`). Real model adapters arrive with the eval (1.10) and the provider switch (2.12).
- **Idempotent.** Only `new` messages are triaged. `drafts.message_id` is unique, so a rerun or a race never creates a second draft.
- `seed_demo` and `fetch` triage new messages by default (`--no-triage` to skip), so a new email reaches "pending draft" with no manual step.

## Consequences

- Swapping in a real model, the real KB or the real memory does not touch the graph.
- The email body goes to the model unmasked, because drafting needs it; only audit payloads are masked. Data is synthetic (ADR 0004). A real deployment would need a data-processing agreement with the provider.
- The keyword baseline reaches 15/15 on the seed inbox only because its keywords were written against those emails. It is a smoke test and an eval baseline, not an accuracy claim.
- The guardrail errs towards false positives: a needless flag costs a review, a missed one could send an unapproved promise.
- `llm.call` rows survive a failed run, but if the database itself is down the `triage.failed` write fails too. The original error is still raised, with the cleanup failure attached.
