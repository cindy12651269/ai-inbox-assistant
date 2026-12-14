# 0016 — v1 evaluation: separate data, held-out tuning, saved results

- **Status:** Accepted
- **Date:** 2026-12-14, task 1.10 (#14)
- **Builds on:** [ADR 0004](0004-synthetic-data-only.md), [ADR 0014](0014-knowledge-base-storage.md)

## Context

The README needs accuracy, cost and latency numbers that anyone can check, on a free model tier that the live demo also uses.

## Decision

- **Own knowledge base** in `evals/`. Five demo passages are too few to measure retrieval, and growing the demo's would change its measured token use.
- **Tuning and reporting are separate.** The minimum vector similarity is chosen on `retrieval_dev.jsonl` only. No gold passage appears in both sets.
- **The product's own search functions** are compared (`text_search`, `vector_search`, `fuse`), with `k = 3` as in the flow.
- **One embedding model**, `nomic-embed-text`, and the hashing baseline. Comparing models is v2.
- **Results are saved per case** and the report is rendered only from them. A run skips finished cases and stops at a token budget (60,000 a day by default), so the demo keeps most of the free 200,000.
- **CI never calls a paid or rate-limited provider.** It compares against saved results and the offline baselines (#84).

## Consequences

- The sets are small and written by the system's author; the report says so.
- Saved model outputs do not show a model getting worse.
