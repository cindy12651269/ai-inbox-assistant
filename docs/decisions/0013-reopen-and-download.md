# 0013 — Reopen a validated extraction, and download the document

- **Status:** Accepted
- **Date:** 2026-12-13, task 1.6a follow-up (#68)
- **Amends:** [ADR 0009](0009-extraction-review.md)

## Context

A wrong value in a `validated` extraction could not be fixed, and a reviewer could not see the document through the API.

## Decision

**Reopen:** `POST /extractions/{id}/reopen` with `expected_version`.

- Only `validated → needs_review`. `approved`, `corrected` and `rejected` stay final.
- The rules of 0009 apply: same identity, 404 for another org, optimistic lock, 409 on a conflict.
- Fields and issues are not changed. The reviewer then approves, corrects or rejects as usual.
- A repeat changes nothing, whatever `expected_version` it sends, as for the other actions. It is recognised by `needs_review` with `reviewed_by` set, which only a reopen produces. `reviewed_by` on such a row names who reopened it.
- It does not touch drafts, sent ones included, and has no path to the send layer.
- The `extraction.reopen` audit row holds ids, status and version before and after. No field value.

**Download:** `GET /extractions/{id}/document`.

- Same reviewer identity. The extraction and the document are both filtered by org; anything else is 404.
- The size is checked before the content is loaded (413).
- `Content-Type` is PDF, PNG or JPEG; any other stored value is served as `application/octet-stream`.
- Always an attachment named `document-<id>.<ext>`, never the sender's file name, with `nosniff`, `Cache-Control: private, no-store` and `Content-Security-Policy: sandbox`.
- A `document.download` audit row (actor, ids, type, size) is committed before the bytes are returned.

**Repeat of `correct`:** a request without `doc_type` is not a repeat of a correction that changed it: 409. The first correction's audit row says whether it did, so no column is needed.

## Consequences

- No migration.
- The audit row of a download records that the file was released, not that it arrived.
- A feature that acts on `validated` extractions (webhook 2.10, invoices 2.14) must decide what a later reopen means for what it already did.
