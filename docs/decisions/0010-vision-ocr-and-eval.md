# 0010 — Vision LLM copies text, the parser still reads the fields; the eval counts wrong values that skip review

- **Status:** Accepted
- **Date:** 2026-12-10, task 1.6b (#10)
- **Builds on:** [ADR 0008](0008-document-storage-and-ocr.md) (`OcrBackend`, the strict field parser)

## Context

Task 1.6 needs a vision LLM as a second OCR backend, and an eval that compares the backends. A vision model can return fields directly, but its mistakes look as clean as its right answers.

## Decision

### The model copies, the parser decides

- The vision backend implements `OcrBackend`. It returns lines of text, one model call per page: `{"lines": [{"text", "certain"}]}`.
- Every rule of `domain/fields.py` applies to it: ambiguous dates and amounts, labels, a larger amount than the total. The eval then compares OCR, not two parsers.
- `certain: true` gives the line confidence 0.9, and `certain: false` gives 0.6. The review threshold is 0.85, so a field from a doubtful line is always flagged.
- **Any doubtful line sends the whole document to review**, as a `text: low_confidence` issue that a reviewer may accept. The parser sees confidence only inside the values it finds, so a doubtful title or an unreadable label would otherwise go unnoticed.
- Replies are validated strictly with Pydantic: no extra keys, a real boolean, at most 400 lines of 300 characters, and no line breaks or control characters inside a line. A run of spaces counts as a column gap, like a tab.

### Opt-in

`certain` is the model's own opinion, and a digit misread with certainty passes. `app.cli.extract` therefore keeps Tesseract as the default and needs `--backend vision`.

### Failures

| Failure | Result |
|---|---|
| Invalid, empty, cut-off or refused reply | `needs_review` with `invalid_model_output` |
| Timeout | `needs_review` with `timeout`, as for Tesseract |
| No server, model or access | The run stops; the documents wait |
| Rate limit or server error | `extraction.failed`; the next run retries |

### Settings

`LLM_PROVIDER` chooses the provider. Ollama needs `OLLAMA_VISION_MODEL`, with no default, because a text-only `OLLAMA_MODEL` cannot read images. OpenAI uses `OPENAI_MODEL` and its prices, and is tested with mocks only.

The documented Ollama model is `qwen3-vl:8b`, which needs a current Ollama (tested on 0.40.21).

### Audit

One `llm.call` row per page: model, tokens, cost, latency, validity. No text and no field value. Each row is committed as soon as its call ends, so it survives a lost race, an error on a later page or a killed process. The engine sets `hide_parameters`, so a database error cannot print field values.

### Eval

- `python -m app.cli.eval_ocr` uses the same `read_document` as production and scores seven items per document: six fields and the document type.
- **The key number is wrong items in a `validated` document. It must be 0; otherwise the command exits with 1.** It also exits with 1 if a backend that ran gave no result for any document. A missing value counts as wrong.
- Wrong items in a reviewed document that have no issue of their own are shown separately. A reviewer sees the document, but nothing points at that field.
- A backend is "skipped" only if its first document finds it unavailable. A later failure counts as errors, so a wrong value already seen is not hidden.
- A vision model runs only if `LLM_PROVIDER` selects it, so a paid model never runs by surprise. It also needs `DATABASE_URL`: every model call is audited, in evals too.

## Alternatives

- **Fields straight from the model:** fewer steps, but it bypasses the label rules, and one confident error would skip review.
- **Token probabilities as confidence:** less subjective than `certain`, but they differ between providers. Reconsider them if the eval shows confident errors.
- **Azure Document Intelligence:** still not built, for the reason in ADR 0008.

## Consequences

- If the model leaves out a line, the parser cannot know. The rules that look for a larger amount or an unread total then have nothing to find.
- Five clean synthetic PDFs show gross errors only. A 0 here does not prove that a backend is safe on real documents; task 1.10 adds more.
- A quote without a "valid until" date raises no issue, so a date that OCR missed on a quote skips review. The eval counts this.
