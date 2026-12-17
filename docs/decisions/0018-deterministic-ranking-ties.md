# 0018 — Ranking ties are broken by source and position

Status: accepted (2026-12-17, #104)

## Context

Both search queries ended with `ORDER BY ..., id`, and `kb_chunks.id` is a random uuid4. The hashing baseline produces many equal scores, so tied chunks ranked differently on every ingest. `test_hashing_retrieval_still_meets_its_gates` failed once on CI (`hybrid@0.15/mrr` 0.5882 against a floor of 0.6) and passed on rerun with the same code.

## Decision

Ties in vector distance and in full-text rank are broken by `(kb_documents.source, kb_chunks.position)`: stable across ingests and meaningful (earlier passages of a file win). The floors in `evals/gates.json` are unchanged.

## Consequences

- The ranking depends only on content, so the gate cannot flake on id order.
- Both queries now join `kb_documents`; the org filter and the model filter are unchanged.
- The render-timeout test uses a 5 s limit instead of 1 s, so the fake `pdftoppm` always starts before the timeout fires.
