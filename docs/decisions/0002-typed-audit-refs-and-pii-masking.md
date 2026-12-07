# 0002 — Typed audit refs alongside PII-masked payloads

- **Status:** Accepted
- **Date:** 2026-12-03, PR #3 (task 1.3, #7), commits 51cd3a0, bb37048, 14286e8

## Context

Every LLM call and state change writes an `audit_log` row, and PII (emails, phone numbers, ID numbers) must never appear raw in it. The first version masked the whole payload with `domain.pii.mask_obj`. Review found two failures:

- About 9% of UUIDs in audited message ids were corrupted, because a run of digits inside a UUID can look like a phone number.
- Microsecond timestamps (e.g. `since = now - 7 days`) also matched the phone pattern, so every real CLI fetch tripped the PII guard.

Masking ids makes the audit trail useless for joining back to rows; not masking anything leaks PII.

## Decision

`app/db/audit.py` `record()` takes two inputs:

- `payload`: free text. Every string in it is masked with `mask_obj`.
- `refs`: internal identifiers and counters, passed as typed values (`UUID`, `datetime`, `int`, `float`, `bool`, `None`, or lists of them). They are serialized, not masked:
  - UUIDs become strings
  - datetimes become UTC ISO-8601 at whole seconds

  Any plain string in `refs` that the masker would change is refused, unless it is UUID-shaped. The error does not echo the value.

The actor is masked. On a key clash, `refs` wins.

## Consequences

- Audit rows can be joined to `messages` by id, and timestamps are exact to the second.
- Callers must decide which values are ids (refs) and which are free text (payload). A property-style test checks that random UUIDs, microsecond UTC datetimes and ints round-trip.
- Passing a string that looks like PII in refs fails loudly instead of leaking.
