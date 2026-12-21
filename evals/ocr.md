# OCR backend eval

Written by `python -m app.cli.eval_ocr` on 2026-12-21, over the synthetic PDFs in `api/app/fixtures/documents`
and their `gold.json`. Each document has 7 items:
6 fields and the document type. A missing value that gold has is wrong.

## Tesseract

| Metric | Result |
|---|---|
| Field accuracy | 33/35 (94.3%) |
| Documents auto-validated | 2/5 |
| **Wrong value that skipped review** (must be 0) | **0** |
| Documents failed (no result) | 0/5 |
| Wrong but not flagged, in a document sent to review | 0 |
| Mean latency per document | 0.21 s |
| Model calls | 0 |
| Tokens | 0 |
| Cost | $0 (no model) |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.21 s |
| INV-2026-0981.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.25 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 0.20 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 0.20 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 0.20 s |

## Vision LLM (Ollama): qwen3-vl:8b

> Not run this time (LLM_PROVIDER is not ollama). These are the results of 2026-12-10.

| Metric | Result |
|---|---|
| Field accuracy | 35/35 (100.0%) |
| Documents auto-validated | 3/5 |
| **Wrong value that skipped review** (must be 0) | **0** |
| Documents failed (no result) | 0/5 |
| Wrong but not flagged, in a document sent to review | 0 |
| Mean latency per document | 29.51 s |
| Model calls | 5 |
| Tokens | 14191 |
| Cost | $0.000000 |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 7/7 | none | needs_review | vendor:low_confidence, document_number:low_confidence, issue_date:low_confidence, due_date:low_confidence, total:low_confidence, currency:low_confidence, text:low_confidence | 78.37 s |
| INV-2026-0981.pdf | 7/7 | none | validated | none | 16.29 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 16.22 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 19.43 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 17.23 s |

## Vision LLM (OpenAI)

Skipped: LLM_PROVIDER is not openai
