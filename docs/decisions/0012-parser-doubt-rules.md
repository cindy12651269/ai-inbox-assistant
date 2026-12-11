# 0012 — Parser doubt rules: dotted dates, lost digits, cut-off text

- **Status:** Accepted
- **Date:** 2026-12-11, 1.6a follow-up (#68)
- **Amends:** [ADR 0008](0008-document-storage-and-ocr.md) (when a value is trusted)

## Context

Review of 1.6a found values that could look certain while being wrong. The rule stays the same: a guess is capped at 0.6, so a human sees it.

## Decision

- **A dotted date with two different parts of 12 or less** (`11.09.2026`) is read day first, and capped unless the document shows a European signal: an amount with a decimal comma (not one shaped like `1,24`, see below), or a currency in `DAY_FIRST_CURRENCIES` (EUR, CHF, PLN, CZK, DKK, NOK, TRY). SEK is left out, because Swedish invoices mostly use ISO dates. A part above 12, or equal parts, leaves one reading.
- **A total shaped like `1,24`** may be `1,240` with a digit lost. It is capped unless every currency the document names is a day-first one, or a printed subtotal plus a tax above zero gives the total. A subtotal alone does not count: it may have lost the same digit. Dot decimals such as `560.00` are not capped, because that would send most ordinary invoices to review.
- **Every value on a truncated line** (over 300 characters) is capped.
- **The total is capped when any text was not read** (a truncated line, or a page with more than 400 lines), because a different total may be in it.
- **The printed arithmetic must hold, or the total is capped.** Line items (lines above the subtotal that end in an amount) must give the subtotal, and the subtotal plus every tax line must give the total. A check with a missing part is skipped. Line items are only used for this check; they are not stored.
- **PDF pages are rendered by calling `pdftoppm` directly**, with a time limit, in a temporary directory that is always removed. `pdf2image` ran `pdfinfo` again without a limit.

## Consequences

- More documents reach review: dotted dates in documents with no European signal, and small comma-decimal totals with no currency.
- A document with shipping or a discount below the subtotal, under a label the parser does not know, reaches review although it is correct.
- A comma-decimal amount anywhere settles a dotted date, even next to a currency such as USD.
