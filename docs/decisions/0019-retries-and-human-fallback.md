# 0019 — Retries and the fallback to a human

- **Status:** Accepted
- **Date:** 2026-12-17, task 1.11 (#15), part 1 (the triage flow)
- **Builds on:** [ADR 0006](0006-triage-claims.md) (claims), amends the failure rows of the flow described in task 1.4

> **2026-12-29:** the background worker does not retry a timeout or connection failure within a run and does not send the message to a human: it stays `new` until the model answers again ([ADR 0029](0029-background-worker.md)). The one-shot commands behave as below.

## Context

Until now an invalid model reply sent the message straight to `needs_human`, and a timeout raised: the run wrote `triage.failed`, released the claim and left the message `new`, to be tried again by the next run, without limit.

## Decision

**Per step (classify, urgency, draft) the flow makes up to 3 calls.** Before retry *n* it waits `1 s × 2^(n-1)` (1 s, then 2 s). `FlowDeps.llm_max_attempts` and `FlowDeps.sleep` are the knobs; the eval sets 1 attempt so its budget and results do not change.

| Failure of a call | Before | After |
|---|---|---|
| Timeout or connection failure (`app.llm.transient`) | run raises, message back to `new`, `triage.failed` | retried; if all 3 fail: `needs_human`, no draft |
| Reply that is not valid JSON for the schema | `needs_human` at once | retried; if all 3 fail: `needs_human`, no draft |
| Rate limit, config error, any other exception | run raises, message back to `new`, `triage.failed` | **unchanged**: not retried (a retry would burn quota or repeat a bug) |

**Audit.** Every attempt writes its own `llm.call` row with `attempt`, `of` and `will_retry` (and the error type, never the model text). When the attempts run out the flow writes `triage.fallback` (`attempts`, `reason`), and the existing `triage.needs_human` row records the state change with the failed step and the reason.

**A retry only repeats a model call.** The flow never sends: a draft is only created, as pending review, after every step produced valid output, and sending stays behind the send layer's consent and approval checks. Retries therefore cannot send an email twice, and a run that ends in `needs_human` has no draft to send.

**The claim lease** is computed for the worst case with retries (`claim_lease_for(timeout, attempts)`), so a live run that is retrying is not taken over.

## Consequences

- A flaky provider costs up to 3× the calls (and tokens) per step before a human sees the message.
- A message whose provider is down for longer than a run no longer waits silently as `new`: it reaches the human queue, with the reason. 2.5 (a queue that survives an outage) is where a long outage is handled.
- Part 2 (extraction): after 3 unexpected errors on one document it becomes `needs_review` with `repeated_failure`. The state table is in the amendment of [ADR 0008](0008-documents-ocr-and-review.md). No migration: failures are counted from the audit log.
