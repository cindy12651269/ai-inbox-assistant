# evals

| Report | Command (from `api/`) | Content |
|---|---|---|
| [ocr.md](ocr.md) | `python -m app.cli.eval_ocr` | OCR backends on the five synthetic PDFs (task 1.6b, [ADR 0010](../docs/decisions/0010-vision-ocr-and-eval.md)) |

**Sample size: 5 synthetic documents.** The numbers in `ocr.md` describe those five files only. They are
not a general accuracy claim.

The vision results use `qwen3-vl:8b`, which needs a current Ollama (tested on 0.40.21).

The eval over emails and more PDFs is task 1.10; see [`SPEC.md`](../SPEC.md).
