# 0024 — Cross-check of two OCR backends

- **Status:** Proposed (for Cindy's review)
- **Date:** 2026-12-22, follow-up #117 (task 1.6b, #10)
- **Builds on:** [ADR 0010](0010-vision-ocr-and-eval.md), [ADR 0021](0021-tesseract-psm-4.md)

## Context

Auto-validation trusts one reader. Tesseract gives each word a confidence; the vision model only says which lines it is "certain" of, and a digit misread with certainty passes (ADR 0010). A single backend's own certainty is not enough to skip a human.

## Decision

When asked, a document is read by two backends (Tesseract first, then the vision model) and **a field is trusted only if both read the same value**.

- Compared per field and for the document type, after the parser has normalized the values. A vendor name ignores letter case and spacing; dates, amounts and currency codes compare exactly. Both backends finding a field missing counts as agreement; the usual missing-field rules still apply to it.
- The stored values are Tesseract's. Each difference is a blocking issue `<field>:backends_disagree`. A difference in the document type is `doc_type:backends_disagree`.
- If the second backend cannot read the document (timeout, invalid JSON from the model, corrupt file and so on), the issue is `document:cross_check_unreadable`. Nothing is auto-accepted. If the first backend cannot read it, the second is not asked.
- The issues of the first backend stay. The second backend's own issues are not merged: independent agreement is the test.
- **Off by default.** `python -m app.cli.extract --cross-check` (Tesseract plus the vision model of `LLM_PROVIDER`; not combined with `--backend vision`). `extract_document` and `extract_new` take `cross_check_with`, default `None`, so default extraction does not change. No migration. The engine is stored as `"tesseract + vision <model>"`.
- The audit row holds issue names (`total:backends_disagree`), never values, as before.
- `eval_ocr` adds a cross-check section when a vision model ran, built from the same readings (no second model call).

## Numbers

Computed offline, with no model call, from the 20-document run of 2026-12-22 in `evals/ocr.md` (synthetic documents, one run each; Tesseract psm 4; qwen3-vl:8b with `think: false` and a 60 s timeout):

| | Tesseract alone | Cross-check |
|---|---|---|
| Auto-validated | 11/20 | 7/20 |
| Wrong value that skipped review | 0 | 0 |
| Sent to review because the vision model was unavailable (timeout) | n/a | 7 |
| Sent to review because of a disagreement | n/a | 3 (INV-2026-1107 and INV-2026-0981 document number, X04 vendor) |

Mean latency: 0.24 s for Tesseract, 33.6 s for the vision model. That is why it is opt-in.

## Consequences

- **Four fewer documents are auto-validated** (X01, X08, X10, X11), all because the vision model timed out, not because of a disagreement. The looping problem is #130.
- **On this sample the cross-check added no safety**: the three disagreements were already flagged by Tesseract's own confidence, and Tesseract alone skipped no wrong value. It is a guard against the case this sample does not contain, a confident misread by one backend.
- **The sample is small and synthetic.** 20 documents are not an accuracy claim. The offline method is exact here only because no field was wrong in both backends; two backends that make the same mistake would agree on it.
- Cost and heat: every cross-checked document waits for the model. Use it for documents where a human review is more expensive than 30 s.
