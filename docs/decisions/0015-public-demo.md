# 0015 — Public demo: its limits, and expiry that deletes audit rows

- **Status:** Accepted
- **Date:** 2026-12-13, task 2.21 (#83)
- **Builds on:** [ADR 0004](0004-synthetic-data-only.md)

## Context

The v1 demo lets anyone type an email, without an account, on free hosting and a free model tier.

## Decision

**Visitors.** `DEMO_MODE=true` turns unauthenticated access on; it is off by default. Each visitor gets a new org with a random id (`demo_sessions`), held in a cookie signed with `DEMO_SECRET`. The existing org scoping keeps visitors apart.

**Limits.** `demo_usage` holds one row per accepted email, with a keyed hash of the IP address. Under one lock, an email is refused when:

| Limit | Default | Over the last |
|---|---|---|
| Emails | 30 | 24 hours |
| Tokens (`gpt-oss-20b` free tier is 200K a day) | 140,000 | 24 hours |
| Tokens (free tier is 8K a minute) | 8,000 | minute |
| Emails per visitor | 5 | hour |

An email reserves 4,000 tokens, replaced by the real usage afterwards. A failed run keeps its reservation. Each call is capped at 1,024 output tokens, and a rate-limit error from the provider is reported to the visitor, never retried.

**Expiry.** A visitor's org is inaccessible after 24 hours and its data is deleted once the app is next awake. The session row, which holds only a random id and two times, stays for 7 days and the org is swept again each time, so that rows written by a run that finished late go too. A visitor being purged is locked, so two sweeps do not collide, and one that fails is recorded and retried.

**Audit of the demo itself.** Starting a session, reserving and settling usage, and purging each write a row. Usage rows carry no visitor link. A refused email changes nothing and writes none, so that abuse cannot grow the audit log.

**The audit exception.** Everywhere else, audit rows are never deleted. Expiry deletes the visitor's audit rows too, because they quote model output about what the visitor typed, and masking does not cover names. One `demo.purge` row with counts only remains.

`services/demo.purge_org` is the only code that does this. It refuses any org that is not an expired row of `demo_sessions`, and those rows are only made with a new random id.

## Consequences

- Audit rows have no `org_id` column, so they are matched by the ids of the org's own objects and by an `org_id` in their payload.
- The database host's history and the model provider's logs can keep copies a little longer.
- Limits count emails as they arrive, so a failed run uses up a place.
- An IPv6 address counts as its /64 for the per-visitor limit.
