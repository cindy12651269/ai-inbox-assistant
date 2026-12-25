# 0014 — Knowledge base: masked chunks, local embeddings, hybrid search

- **Status:** Accepted
- **Date:** 2026-12-13, task 1.7, parts A (storage) and B (retrieval) (#11)
- **Builds on:** [ADR 0002](0002-typed-audit-refs-and-pii-masking.md), [ADR 0004](0004-synthetic-data-only.md)

## Context

Drafts cite from five fixed passages that every org shares. Task 1.7 needs a knowledge base per org, searched by meaning and by words, on free tiers only. 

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

Text is masked paragraph by paragraph before it is split, and only the masked text is stored, embedded, indexed and cited. Odd spaces are made plain and invisible characters (zero-width spaces, direction marks, variation selectors, fillers) removed first, so that they cannot hide a number or an address. Where removal would glue a number to a word, a space is left, but not inside an address. Joined emoji come apart as a result.

Packed paragraphs are not masked again: across a blank line `mask()` reads a date and a list number as one phone number. A number written with a blank line in the middle is masked before packing, unless a date is part of it.

- **Trade-off:** the business's own support email and phone number are masked too, so a draft cannot quote them. A reviewer has to add them.
- The alternative, storing the original and masking only what is embedded, would keep them but put raw personal data in the database and in citations. It was not chosen.
- `mask()` covers emails, phone numbers and long IDs, in any script and however they are joined to words. It does **not** cover names, street addresses, or numbers and addresses written out in words ("name at example dot com"). It prefers to mask too much: `555 0134` is masked even if it is not a phone number.

**Ingest**

- `.md` and `.txt` through `python -m app.cli.kb`; an upload API comes with the UI (2.1).
- A paragraph over 2000 characters is refused, which bounds the masker's work.
- A file name the masker would change is refused, also when the number is joined to letters or `_`.
- The same masked text and model means no call and no write. Anything else replaces the document's chunks in one transaction, with no transaction open during model calls.
- Audit: `embedding.call` per batch (failures included), `kb.ingest`, `kb.delete`. Ids and counts only.

**Retrieval** (part B)

- Two rankings of up to 20 passages: cosine distance over `embedding`, and Postgres full-text rank. Merged by reciprocal rank fusion (k = 60), which needs no common score scale. The draft gets the best three.
- Full-text terms are **OR-ed**. ANDed, as `websearch_to_tsquery` does by default, a whole email matches nothing.
- A vector match needs a minimum similarity (0.15 for the baseline, 0.5 for `nomic-embed-text`), so an unrelated email is not given the nearest passages anyway. First values, to be tuned by the retrieval eval.
- **Both methods filter by `org_id` and `embedding_model`.** Passages of different models are never compared or returned together. The vector query filters in a `MATERIALIZED` step first, because a distance between different sizes is an error.
- An org with no knowledge base gets no passages and no model call. A knowledge base with nothing under the current model is an **error**, not an empty answer. After a model change, files not yet ingested again are not searched.
- The query is the subject and body, cut to 2000 characters and masked like the documents.
- The query embedding is audited as `embedding.call` with the triage run, failures included. A failed call fails the run, and the message stays `new` (retries are 1.11).
- Postgres only. SQLite tests use a stand-in from `tests/`; the app has none, so it cannot fall back to fixed passages.

## Consequences

- The chunk hash is over masked text, so a change that only touches masked characters is "unchanged". The stored text would be the same.
- A paragraph without blank lines, such as a long list, has to be broken up before it can be ingested.
- A hosted demo cannot run Ollama, so it uses the baseline and full-text search.

## Amendment (#79, 2026-12-17): year ranges and dated file names

- **`mask()` keeps a year range** such as `2025-2026` or `FY2025–2026` (two years 1900–2099, the second 1 to 10 years after the first). Eight digits in that shape are a school or budget year far more often than a phone number. It is *not* kept when a digit, `+`, `(` or a dash touches it (`+1 2025-2026`, `415 555 2025-2026`), when the second year is not later, or when it is written without the dash (`20252026`). The cost: a real 4-4 phone number such as `2025-2026` is not masked. That is accepted; it is the one shape that cannot be told apart.
- **A file name with a calendar date written with `_` or `.`** (`notes_2026_12_13.md`) is read as that date before the name is checked. `2026_13_13` is not a date and is still refused.
- **Stopwords are dropped before the 100-term cap** of the full-text query (Postgres removes them anyway), so words late in a long email are still searched.
- **A knowledge base embedded with another model is checked before the first LLM call** (`check_ready`, in `triage_new` once and in `triage_message` before the claim). The run stops with the reason, nothing is claimed or billed, and `cli.triage` prints it instead of `failed=N`.

## Amendment (#16, 2026-12-25): upload through the review API

- **The file is the raw request body** (`POST /kb/documents`, name in `X-File-Name`), not a multipart form. The route declares no body, so the token and the owner role are checked before anything is read, and reading stops at the first piece over 200,000 bytes, with or without `Content-Length`.
- **50 documents per org**, for uploads through the API; the CLI is not limited. The count is checked before the model call, so a full knowledge base costs nothing, and again under a per-org advisory lock in the transaction that inserts. A replacement is allowed at the limit.
- **Refusals are audited** as `kb.upload_refused` with a reason code and a size, never the name or content. Requests with no valid member get no row.
- **The date listed is when the name was first added:** a replacement keeps it, as there is no `updated_at` column.
