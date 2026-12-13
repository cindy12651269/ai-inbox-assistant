# 0009 — Extraction review: one decision per extraction, corrections validated again, audit by field name

- **Status:** Accepted
- **Date:** 2026-12-10, task 1.6a, PR 2 (#10)
- **Amended by:** [ADR 0013](0013-reopen-and-download.md) (reopen, document download, one repeat rule)
- **Builds on:** [ADR 0007](0007-review-api-and-send-layer.md) (review rules), [ADR 0008](0008-document-storage-and-ocr.md) (the `needs_review` queue)

## Context

ADR 0008 puts every doubtful extraction in `needs_review`. A human now has to accept it, fix it or reject it. Draft review already has rules for identity, org scoping, locking and repeats, and a reviewer should not have to learn a second set.

## Decision

```
needs_review ─approve─▶ approved
needs_review ─correct─▶ corrected
needs_review ─reject──▶ rejected
```

- **The rules of 1.5 apply:** dev reviewer identity that fails closed, 404 for another org, an optimistic lock on `version` and `status`, 409 on a conflict, and a repeat that changes nothing and writes no audit row.
- **Only `needs_review` can be reviewed.** A `validated` extraction answers 409, like one that was already reviewed.
- **Approve accepts non-blocking issues** (`low_confidence`, `not_found`). Any other issue, including a code added later, needs a correction first: 422 with the list.
- **Correct fixes fields and approves in one step.**
  - It can also set the document type. Otherwise a document of unknown type could only be rejected.
  - The whole document is validated again. A blocking issue that is left refuses the correction and nothing is stored. Non-blocking issues of other fields are accepted and stay on the row.
  - A changed field gets confidence 1.0 and no page, because the value came from a person. A value sent unchanged is ignored, so a form may send every field.
  - `original_fields` never changes. The original document type is in the `extraction.create` audit row.
- **A corrected total must be a plain number such as `1240.00`.** `validate()` strips commas, so `2.315,50` would be stored as 2.3155.
- **Audit rows carry field names and issue codes, never a value.** The reject reason is stored as typed on the extraction and masked in the audit row, as for drafts. It is capped at 1000 characters.

A correction counts as a repeat when applying it to `original_fields` gives what is stored, and any document type it names matches. This needs no extra column.

## Alternatives

- **Saving a correction without approving it** would need a draft state and a second step. No one needs it yet.
- **Parsing local number formats** in corrections would guess between 1,240 and 1.24, the same guess that sends OCR values to review.

## Consequences

- A wrong value in a `validated` extraction cannot be reopened or fixed through the API. A reopen action is proposed for when the web UI (2.1) needs it (#68).
- No endpoint returns the document itself, so a reviewer cannot yet see the PDF through the API (#68).
- Masking covers emails, phone numbers and long IDs. A vendor name or an amount typed into a reject reason reaches the audit row.
