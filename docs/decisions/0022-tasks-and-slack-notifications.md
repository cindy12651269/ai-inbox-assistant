# 0022 — Tasks and Slack notifications

- **Status:** Accepted (plan approved by Cindy before implementation)
- **Date:** 2026-12-21, task 1.9 (#13)
- **Builds on:** [ADR 0020](0020-contact-memory.md) (same version and org-scoping pattern), [ADR 0007](0007-review-api-and-send-layer.md) (reviewer identity)

## Context

Urgent messages and to-dos need to reach people where they work. Slack is the channel; the notice must never carry the content of an email.

## Decision

**Table `tasks`** (migration 0009): `id`, `org_id`, `message_id` (nullable, FK), `kind` (`todo` | `callback` | `urgent`), `status` (`open` | `done` | `cancelled`), `title` (1 to 200 characters, stored masked), `urgency` (the triage levels), `dedupe_key`, `notified_at`, `created_by`, timestamps and `version`. CHECK constraints on `kind`, `status`, `urgency` and the title length. Unique `(org_id, dedupe_key)`: a NULL key may repeat, a key may not.

**Org scoping and versions.** Every service function takes `org_id`; another org's task is "not found". `PATCH /tasks/{id}` needs the `expected_version` the caller read: `UPDATE ... WHERE version = :expected` bumps it, and a stale one is HTTP 409.

**Urgent messages are tasks too.** When the flow rates a message `urgent`, it creates one task of kind `urgent` with `dedupe_key = "urgent:<message id>"`. The key is unique, so a rerun of the flow cannot make a second task, and so cannot notify twice. Its title is fixed text; nothing of the message is copied. Why not a column on `messages`: one table carries both kinds of notice, with one idempotency mechanism.

**Audit.** `task.create` and `task.update` record ids, kind, urgency, status, title length and the names of changed fields. Never the title.

**No delete.** Tasks are closed (`done`, `cancelled`), not removed. A delete endpoint would be a data-deletion change and needs its own review.

**Downgrade of 0009 refuses while any task exists** (like 0004 and 0008).

**Demo.** The tasks routes are not mounted in the public demo, and the demo purge deletes tasks before messages.

## Consequences

- Part 1 (this PR): table, rules, service, API. Part 2: the Slack notifier, wired to the flow and to `POST /tasks`.
- There is no LLM step that extracts to-dos from a message yet. Tasks come from reviewers (`POST /tasks`) and from the urgent marker. Extracting them with the model is a new flow step and a new eval: left for v2.
