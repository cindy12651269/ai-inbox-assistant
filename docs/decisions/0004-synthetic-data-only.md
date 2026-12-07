# 0004 — Synthetic data only

- **Status:** Accepted
- **Date:** 2026-12-02 (c13b896, `SPEC.md` non-negotiables)

## Context

This is a public portfolio project. The repo, the demo and the eval set are visible to anyone. It handles exactly the kind of data that must not leak: customer emails, phone numbers, invoices.

## Decision

- All data is synthetic, in a generic small-business customer-service domain (quotes, complaints, invoices, scheduling, other).
- Fixtures use `example.*` email domains and 555-01xx phone numbers (see `app/mail/fixtures.py`).
- The demo account uses preloaded synthetic messages instead of a live mailbox. Gmail stays in OAuth test mode.
- Eval emails, PDFs and gold answers in `evals/` are generated, not collected.
- No secrets in git: `.env` and `api/.secrets/` are ignored.

## Consequences

- The repo, demo and eval results can be shared freely.
- Eval accuracy describes performance on synthetic data. Real-world performance would need a separate, private evaluation.
- PII masking is still implemented and tested, because the code must be safe with real data even though the repo never contains any.
