# ADR 0030: Cache step results in Postgres; no LangGraph checkpointer

Date: 2026-12-30 · Status: accepted (plan approved before implementation), task 2.6 (#21)

- **Builds on:** [ADR 0006](0006-triage-hardening.md) (claims), [ADR 0025](0025-tenant-isolation.md) (RLS)
- **Amends:** [ADR 0005](0005-triage-flow.md) (nodes now cause one write; durable checkpoints are not built) and [ADR 0029](0029-background-worker.md) (what counts as an answer)

## Context

After a failed run, the next run repeated every model call. The task as first written asked for LangGraph checkpoints in Postgres, to resume after human review.

## Decision: a step table, not a checkpointer

The graph has no work after `human_review`: sending belongs to the send layer. The pause stays the pending draft, and `drafts` stays the only record of approval. An `interrupt()` would add a second one.

- **`langgraph-checkpoint-postgres`:** its tables have no `org_id` and no table-name setting. An owner migration could add the column and RLS, but its own connection bypasses the per-transaction org binding, every library schema change would need a matching Alembic revision, its `CONCURRENTLY` indexes need an autocommit block, and its keys have no foreign key to `messages`.
- **Our own checkpointer:** the graph state holds the message body, passages and memories, so every checkpoint would copy them unless the state were redesigned, and we would maintain the whole interface.
- **LangGraph's node cache:** no Postgres backend in the installed version, and its default key uses pickle.

## How it works

- **Table** `triage_steps` (migration 0015): one row per message and step, with the validated JSON output, the model and a SHA-256 key. No message text and no address. The output can echo personal data and is not masked, as with `drafts.body`.
- **Key:** format version, step, provider, endpoint, configured model, fixed and configured settings, output limit, output schema, system prompt and user prompt. The user prompt holds the input and every earlier result, so a later step reruns only if it would be sent something else. Retrieval is not cached: new passages or memories rerun the draft only.
- **Write:** right after each valid step, the claim check, the row and that step's `llm.call` rows are one transaction. A run that lost its claim writes no step and stops: the claim is also read before each model and embedding call. A failed write does not fail the run: its audit rows stay buffered and are written later, once.
- **Read:** a database error or a row that no longer validates is a miss. A reused step writes `triage.step_reused` with no tokens or cost, so `/usage` does not count it. The guardrail always runs again.
- **Deleted** in the transaction that stores the outcome (`drafted`, `needs_human`, the worker's give-up). Rows exist only for messages in progress or waiting after a failure.
- **Worker:** a run in which no model call was answered is neutral. It does not end an outage, reset the failure count, or give or clear a strike.
- **Off** in the public demo, which never runs a message twice, and in the eval and measurements, which build the graph without a claim.

## Limits

- A provider that changes the model behind the same name (a repointed alias, a re-pulled Ollama tag) does not change the key.
- A crash between a model's reply and the commit repeats that one call, and its audit row is lost, as before.
- The claim is read before each model and embedding call. A takeover in the moment between that read and the call still costs that one call.
- If a commit is applied but not acknowledged and the database then stays unreachable, nothing further can be written either way.
- There is no command to triage a `needs_human` or drafted message again, so changed prompts rerun steps only for failed and waiting messages.
