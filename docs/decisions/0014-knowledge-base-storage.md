# 0014 — Knowledge base: masked chunks, local embeddings, one column for every model

- **Status:** Accepted
- **Date:** 2026-12-13, task 1.7, first part (#11)
- **Builds on:** [ADR 0002](0002-typed-audit-refs-and-pii-masking.md), [ADR 0004](0004-synthetic-data-only.md)

## Context

Drafts cite from five fixed passages that every org shares. Task 1.7 needs a knowledge base per org, searched by meaning and by words, on free tiers only. This ADR covers storage and ingest; retrieval is added to it in the next part.

## Decision

**Storage** (migration 0006)

- `kb_documents` (one per org and file name) and `kb_chunks`, both with an indexed `org_id`.
- A chunk's foreign key is `(document_id, org_id)`, so the database refuses a chunk under another org's document.
- `embedding` is a pgvector `vector` with **no fixed dimension**, so embedding models of different sizes can be compared. **Every vector query must filter by `embedding_model`.**
- No ANN index: an exact search within one org is fast enough at this size, and an index would need a fixed dimension.
- A GIN index on `to_tsvector('english', text)` for full-text search, Postgres only.
- Downgrade drops both tables and keeps the extension. The files can be ingested again.

**Embeddings**

- `ollama` with `nomic-embed-text`: local and free.
- `baseline`: deterministic word hashing. **Not a model.** For tests, CI and a demo without Ollama.
- Chosen with `EMBEDDING_PROVIDER` and `OLLAMA_EMBEDDING_MODEL`, with the rules of the LLM provider: no silent fallback.

**Masking: only masked text is kept**

Text is masked paragraph by paragraph before it is split, and only the masked text is stored, embedded, indexed and cited. Odd spaces are made plain and format characters (Unicode `Cf`, such as zero-width spaces and direction marks) removed first, so that they cannot hide a number or an address. Where removal would glue a number to a word, a space is left. Joined emoji come apart as a result.

Packed paragraphs are not masked again: across a blank line `mask()` reads a date and a list number as one phone number. A number written with a blank line in the middle is therefore not caught.

- **Trade-off:** the business's own support email and phone number are masked too, so a draft cannot quote them. A reviewer has to add them.
- The alternative, storing the original and masking only what is embedded, would keep them but put raw personal data in the database and in citations. It was not chosen.
- `mask()` covers emails, phone numbers and long IDs, **not names**.

**Ingest**

- `.md` and `.txt` through `python -m app.cli.kb`; an upload API comes with the UI (2.1).
- A paragraph over 2000 characters is refused, which bounds the masker's work.
- A file name the masker would change is refused, also when the number is joined to letters or `_`.
- The same masked text and model means no call and no write. Anything else replaces the document's chunks in one transaction, with no transaction open during model calls.
- Audit: `embedding.call` per batch (failures included), `kb.ingest`, `kb.delete`. Ids and counts only.

## Consequences

- The chunk hash is over masked text, so a change that only touches masked characters is "unchanged". The stored text would be the same.
- A paragraph without blank lines, such as a long list, has to be broken up before it can be ingested.
- A hosted demo cannot run Ollama, so it uses the baseline and full-text search.
