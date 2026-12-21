# 0021 — Tesseract page segmentation mode 4

- **Status:** Accepted (reviewed by Cindy, 2026-12-21)
- **Date:** 2026-12-21, follow-up #71 (task 1.6b, #10)
- **Builds on:** [ADR 0008](0008-document-storage-and-ocr.md), [ADR 0010](0010-vision-ocr-and-eval.md)

## Context

With `--psm 6` (one uniform block of text) Tesseract drops the large bold title line, so four of the five synthetic PDFs got `doc_type:low_confidence` and none was auto-validated. `--psm 4` (one column of variable-size text) reads the title.

## Decision

Tesseract reads with `--psm 4` by default. The mode is configurable: `TESSERACT_PSM` (allowed: 3, 4, 6, 11) sets `Settings.tesseract_psm`, and `TesseractBackend(psm=...)` takes it. Anything else fails at start-up.

Measured with `python -m app.cli.eval_ocr` on 2026-12-21 (`evals/ocr.md`):

| | `--psm 6` | `--psm 4` |
|---|---|---|
| Documents auto-validated | 0/5 | 2/5 |
| Field accuracy | 34/35 | 33/35 |
| Wrong value that skipped review | 0 | 0 |

The new wrong value is a document number; it is flagged `document_number:low_confidence`, so it goes to review.

## Consequences

- More documents are validated without a human (2/5 instead of 0/5). No measured wrong value skips review.
- **The sample is only 5 documents, all synthetic and from one generator.** "0 wrong values skipped review" is an observation on this sample, not a guarantee. Do not read 2/5 as a rate. Real scans will differ; widen the sample before trusting the rate.
- A deployment that prefers the old behaviour sets `TESSERACT_PSM=6`.

## Not decided here

Left for a v2 follow-up: `think: false` for qwen3-vl, and a cross-check of the two backends.
