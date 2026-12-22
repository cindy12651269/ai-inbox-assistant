# OCR backend eval

Written by `python -m app.cli.eval_ocr` on 2026-12-22, over the synthetic PDFs in `api/app/fixtures/documents`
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
| Mean latency per document | 0.25 s |
| Model calls | 0 |
| Tokens | 0 |
| Cost | $0 (no model) |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.30 s |
| INV-2026-0981.pdf | 6/7 | document_number | needs_review | document_number:low_confidence | 0.27 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 0.21 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 0.21 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 0.23 s |

## Vision LLM (Ollama): qwen3-vl:8b

| Metric | Result |
|---|---|
| Field accuracy | 35/35 (100.0%) |
| Documents auto-validated | 4/5 |
| **Wrong value that skipped review** (must be 0) | **0** |
| Documents failed (no result) | 0/5 |
| Wrong but not flagged, in a document sent to review | 0 |
| Mean latency per document | 11.13 s |
| Model calls | 5 |
| Tokens | 12037 |
| Cost | $0.000000 |

| Document | Correct | Wrong items | Result | Issues | Latency |
|---|---|---|---|---|---|
| INV-2026-1107.pdf | 7/7 | none | validated | none | 12.54 s |
| INV-2026-0981.pdf | 7/7 | none | validated | none | 9.04 s |
| Q-2026-0114.pdf | 7/7 | none | validated | none | 9.05 s |
| INV-2026-1152-no-total.pdf | 7/7 | none | needs_review | total:missing | 15.27 s |
| INV-2026-2087-eur.pdf | 7/7 | none | validated | none | 9.74 s |

## Vision LLM (OpenAI)

Skipped: LLM_PROVIDER is not openai
