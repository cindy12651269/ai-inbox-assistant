# 0008 — Documents: files in Postgres, OCR behind `OcrBackend`, label-based fields, doubt goes to a human

- **Status:** Accepted
- **Date:** 2026-12-10, task 1.6a (#10)
- **Amends:** [ADR 0001](0001-mail-provider-interface.md) (`InboundMessage.attachments` now describes files and can load them)

## Context

Attachments were parsed by name but never stored. Task 1.6 needs the files, their text, and structured fields with a confidence, with anything doubtful sent to a human. Task 1.6 is split:

| Part | Content |
|---|---|
| 1.6a, PR 1 (this ADR) | Storage, OCR, field extraction, queue state, synthetic PDFs |
| 1.6a, PR 2 | Review endpoints |
| 1.6b | Vision LLM backend, and an eval that compares the backends |

## Decision

### Storage

- **Files are stored in Postgres** (`documents.content`, `bytea`). A message and its files commit together, org scoping works as on every other table, and the free-tier deploy needs no disk or bucket. The column is deferred, so listing documents does not load bytes.
- **Limits:** 10 MB per file and 10 files per message. PDF, PNG and JPEG only, decided by the first bytes of the file. The declared type and the file name only decide whether a file is worth downloading.
- **Inline images are skipped**, because they are mostly signature logos. A photo that a mail client marks as inline is skipped too.
- **A refused file never blocks its message.** The `mail.fetch` audit row lists the reason codes. File names are never audited, because they can contain a person's name.

### Dedup per org by sha256

- The same bytes are stored once per org: one `documents` row, one `message_attachments` row per message that carried it, one extraction. Two orgs never share a row.
- `INSERT … ON CONFLICT (org_id, sha256) DO NOTHING`, then the existing row is read. When two fetches store the same file at once, the second waits for the first and reuses its row.
- Rows are inserted in sha256 order, so two batches that share several files cannot deadlock on them.

### No network call inside a transaction

`fetch_and_store` works in three steps:

1. Fetch the messages, look up which are already stored, and end that read transaction.
2. Download and check every attachment of the new messages.
3. Store documents, messages, links and the audit row in one transaction.

The batch is still all or nothing, so a failed download stores nothing and the next run retries it. The cost is that a batch's files are held in memory until step 3. Task 2.5 (background queue) is the place to change that.

### OCR

- `OcrBackend.read(content, content_type)` returns pages of lines of words, each word with a confidence. Backends return text, not fields, so the same parser runs on every backend and 1.6b can compare them fairly.
- **Tesseract** is the first backend: poppler renders the pages, pytesseract reads them. Limits: 10 pages, 2400 px on the longest side, 40 million pixels per image, 30 s per PDF page render and 60 s per page of OCR.
- **OCR runs from a CLI** (`python -m app.cli.extract`), not during the mail fetch, so slow OCR cannot hold up intake. No transaction is open while it runs.

| Failure | Result |
|---|---|
| Corrupt, encrypted, too many pages, image too large, timeout | An extraction with no values and the reason as an issue, in `needs_review` |
| Tesseract or poppler missing | The run stops; `extraction.failed` is audited; the document waits for the next run |
| Unexpected error | `extraction.failed` with the error type only; the run continues; the next run retries, **up to 3 failures** (amended by task 1.11, below) |

### Fields and confidence

- Fields: vendor, document number, issue date, due date ("valid until" on a quote), total, currency. Each has a value, a confidence and its source page.
- The parser is label-based, with no model. A field's confidence is the lowest OCR confidence among the words of its value.
- **A guess is capped at 0.6, below the 0.85 threshold, so it always reaches a human.** A value is trusted only when all of these hold:
  - Its label starts the line and the value ends it. `Net total: 1,000.00` and `INV-2026-1 107` both fail this. The second is real: it is how Tesseract read `INV-2026-1107`.
  - The document gives no different value for the same field.
  - It has one reading. A bare `$` (USD, CAD or AUD), `03/04/2026` and `1,240` do not.
  - For the total: no amount in the document is larger, and no total-like line was left unread. This catches a net amount taken for the total.
  - For the vendor: the name has no digit, colon, document word or column gap in it.
  - For a document number or due date: the label fits the document type.
- **The document type can be a guess too.** Without a clear title line it gets a `low_confidence` issue. A line that starts with another kind of document (credit note, receipt, statement) makes it `unknown`.
- This replaced a list of special cases after review found 26 inputs where a wrong value passed as certain. The strict rule sends more correct documents to review, which is the safer error.

### Every issue goes to review

- **An extraction with any issue is `needs_review`, blocking or not. Only one with no issue at all is `validated`.**
- Some issues are *non-blocking*: `low_confidence`, and `not_found` for an invoice without a due date. That only means a reviewer may approve them as they are (PR 2). It never lets an extraction skip the queue.
- Blocking issues, such as a missing total, must be corrected before approval.

### Migration 0005

- Adds `documents`, `message_attachments` and `extractions`, with a CHECK on the status. Messages stored before 0005 are not backfilled.
- **The downgrade drops all three tables, including the stored files and every review. This differs from 0004, whose downgrade refuses when data would be lost.**
  - 0004 refuses because the older code would misread the remaining rows and could send a message twice. The code before 0005 does not know these tables, so nothing can be misread.
  - The data is still lost. Back up `documents` and `extractions` before downgrading.
  - On Postgres, a downgrade to 0003 that 0004 refuses rolls back as a whole, so the 0005 tables survive it (checked live).

### Amendment (task 1.11, #15): repeated failure goes to a human

Before, a document that raised an unexpected error was retried by every run, without limit. Now:

| State | Before | After |
|---|---|---|
| Document, no extraction, 1st or 2nd unexpected error | stays without extraction; next run retries | same |
| Document, no extraction, **3rd** unexpected error | same, forever | extraction created: `needs_review`, no values, blocking issue `document: repeated_failure`; audited as `extraction.repeated_failure` (`failures`, `from_status: none`, `to_status: needs_review`); never retried |
| `OcrUnavailable` (program missing) | stops the run, document waits | same; does **not** count as a failure of the document |

The count is the number of `extraction.failed` audit rows of that document (no new column, no migration). A reviewer sees the document in the queue with the reason code; as with every blocking issue they must correct the fields or reject it. Every failure and the hand-over are audited, with the error type only.

## Alternatives

- **Azure Document Intelligence** is an optional later backend behind `OcrBackend`. It is not built, because it needs a paid-capable Azure account.
- **Object storage (S3, Supabase Storage)** would keep the database small, but adds a service, credentials and a second thing to keep consistent. Reconsider it if files outgrow the free-tier database.
- **An LLM for field extraction** belongs to 1.6b, where its cost and accuracy can be measured against this baseline.

## Consequences

- The parser reads documents with English labels. A document without them ends in the review queue.
- A character that Tesseract misreads with high confidence, in a value that still looks normal, is not caught. The 1.6b eval should measure how often that happens.
- Every PDF or image that is not an invoice or quote (a CV, a photo) also reaches the queue, as `doc_type: unknown`. A reviewer rejects it.
- `validated` extractions are not seen by a human. Later tasks that act on them (2.10, 2.14) must decide whether that is enough. ([ADR 0042](0042-extraction-webhook.md): yes, with the status in the event. [ADR 0048](0048-quickbooks-invoices.md): no, a person confirms each invoice.)

### Amendment (#71, 2026-12-17): a quote without "valid until"

A quote with no "valid until" date now gets the non-blocking issue `due_date:not_found`, as an invoice without a due date does, so it goes to review instead of being validated unseen when OCR missed the line. A quote that has the date is unchanged.
