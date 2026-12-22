# OCR backend eval

Written by `python -m app.cli.eval_ocr` on 2026-12-22, over the synthetic PDFs in `api/app/fixtures/documents` and
`api/app/fixtures/ocr_eval` (a wider sample: other labels, formats, currencies, scans from clean to poor)
and their `gold.json`. Each document has 7 items:
6 fields and the document type. A missing value that gold has is wrong.

## Tesseract

| Metric | Result |
|---|---|
| Field accuracy | 134/140 (95.7%) |
| Documents auto-validated | 11/20 |
| **Wrong value that skipped review** (must be 0) | **0** |
| Documents failed (no result) | 0/20 |
| Wrong but not flagged, in a document sent to review | 0 |
| Mean latency per document | 0.24 s |
| Model calls | 0 |
| Tokens | 0 |
| Cost | $0 (no model) |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.30 s |
| INV-2026-0981.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.25 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 0.19 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 0.20 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 0.20 s |
| X01-text-us-net30.pdf | 7/7 | none | validated | none | 0.21 s |
| X02-text-gbp-quote.pdf | 7/7 | none | validated | none | 0.21 s |
| X03-text-chf.pdf | 7/7 | none | validated | none | 0.21 s |
| X04-text-eur-dot-dates.pdf | 6/7 | vendor | needs_review | vendor:low_confidence | 0.21 s |
| X05-text-estimate.pdf | 7/7 | none | validated | none | 0.21 s |
| X06-text-no-due.pdf | 7/7 | none | needs_review | due_date:not_found | 0.20 s |
| X07-text-no-currency.pdf | 7/7 | none | needs_review | currency:missing | 0.20 s |
| X08-text-long-number.pdf | 7/7 | none | validated | none | 0.22 s |
| X09-scan-good.pdf | 7/7 | none | validated | none | 0.29 s |
| X10-scan-medium.pdf | 7/7 | none | validated | none | 0.27 s |
| X11-scan-poor.pdf | 7/7 | none | validated | none | 0.27 s |
| X12-scan-gbp-quote.pdf | 7/7 | none | validated | none | 0.27 s |
| X13-scan-eur.pdf | 6/7 | vendor | needs_review | vendor:low_confidence | 0.27 s |
| X14-scan-no-total.pdf | 7/7 | none | needs_review | total:missing | 0.28 s |
| X15-scan-small.pdf | 5/7 | total, currency | needs_review | currency:missing, total:missing | 0.27 s |

## Vision LLM (Ollama): qwen3-vl:8b

| Metric | Result |
|---|---|
| Field accuracy | 91/140 (65.0%) |
| Documents auto-validated | 8/20 |
| **Wrong value that skipped review** (must be 0) | **0** |
| Documents failed (no result) | 0/20 |
| Wrong but not flagged, in a document sent to review | 0 |
| Mean latency per document | 33.60 s |
| Model calls | 20 |
| Tokens | unknown |
| Cost | unknown |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 7/7 | none | validated | none | 12.44 s |
| INV-2026-0981.pdf | 7/7 | none | validated | none | 9.13 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 9.05 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 15.25 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 9.72 s |
| X01-text-us-net30.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.27 s |
| X02-text-gbp-quote.pdf | 7/7 | none | validated | none | 16.38 s |
| X03-text-chf.pdf | 7/7 | none | needs_review | vendor:low_confidence, document_number:low_confidence, issue_date:low_confidence, due_date:low_confidence, total:low_confidence, currency:low_confidence, text:low_confidence | 32.14 s |
| X04-text-eur-dot-dates.pdf | 7/7 | none | needs_review | vendor:low_confidence, document_number:low_confidence, issue_date:low_confidence, due_date:low_confidence, total:low_confidence, currency:low_confidence, text:low_confidence | 52.56 s |
| X05-text-estimate.pdf | 7/7 | none | validated | none | 16.87 s |
| X06-text-no-due.pdf | 7/7 | none | needs_review | due_date:not_found | 15.36 s |
| X07-text-no-currency.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.15 s |
| X08-text-long-number.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.15 s |
| X09-scan-good.pdf | 7/7 | none | validated | none | 17.44 s |
| X10-scan-medium.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.14 s |
| X11-scan-poor.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.13 s |
| X12-scan-gbp-quote.pdf | 7/7 | none | validated | none | 23.70 s |
| X13-scan-eur.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.12 s |
| X14-scan-no-total.pdf | 7/7 | none | needs_review | total:missing | 20.94 s |
| X15-scan-small.pdf | 0/7 | vendor, document_number, issue_date, due_date, total, currency, doc_type | needs_review | document:timeout | 60.12 s |

## Vision LLM (OpenAI)

Skipped: LLM_PROVIDER is not openai

## Cross-check: Tesseract + vision qwen3-vl:8b (ADR 0024)

> Computed offline, with no model call, from the two sections above (the 20-document run of 2026-12-22). Sample: 20 synthetic documents, one run each. The vision timeout in that run was 60 s. This is not an accuracy claim. A field is trusted only if both backends read it the same; a document the vision model could not read goes to review.

| Metric | Result |
|---|---|
| Documents auto-validated | 7/20 (Tesseract alone: 11/20) |
| **Wrong value that skipped review** (must be 0) | **0** |
| Sent to review: vision unavailable (timeout) | 7 |
| Sent to review: backends disagree on a field | 3 |
| Mean latency per document | not measured: 33.6 s vision plus 0.24 s Tesseract |

| Document | Cross-check | Reason |
|---|---|---|
| INV-2026-1107.pdf | needs_review | document_number:backends_disagree |
| INV-2026-0981.pdf | needs_review | document_number:backends_disagree |
| X04-text-eur-dot-dates.pdf | needs_review | vendor:backends_disagree |
| X01, X07, X08, X10, X11, X13, X15 | needs_review | document:cross_check_unreadable (vision timed out) |
| INV-2026-1152-no-total, X06, X14 | needs_review | the usual missing-field issue (total or due date) |
| Q-2026-0114, INV-2026-2087-eur, X02, X03, X05, X09, X12 | validated | both agree |
