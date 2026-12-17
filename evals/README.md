# evals

| Report | Command (from `api/`) | Content |
|---|---|---|
| [report.md](report.md) | `python -m app.cli.eval` | The v1 evaluation (task 1.10): classification, retrieval, citation, documents |
| [ocr.md](ocr.md) | `python -m app.cli.eval_ocr` | OCR backends on the five synthetic PDFs (task 1.6b, [ADR 0010](../docs/decisions/0010-vision-ocr-and-eval.md)) |

**Sample size: 5 synthetic documents.** The numbers in `ocr.md` describe those five files only. They are
not a general accuracy claim.

The vision results use `qwen3-vl:8b`, which needs a current Ollama (tested on 0.40.21).

## Task 1.10: running it

From `api/`:

```bash
python -m app.cli.eval                 # run what is not finished, then write evals/report.md
python -m app.cli.eval --report-only   # render the saved results, call nothing
```

The keyword baseline always runs. A real model runs when `LLM_PROVIDER` chooses one (the settings of [deploy.md](../docs/deploy.md#limits)) and needs `DATABASE_URL`. Its calls are at least 7 seconds apart (`--min-interval`), for Groq's 10 requests a minute, and after a rate-limit refusal it waits the retry-after once. One run makes at most 60 requests (`--max-requests`), because the account allows 100 a day; it ends by saying how many cases are left, or `COMPLETE`. It also stops at 60,000 tokens in 24 hours (`--token-budget`), because the live demo shares the account; run it again to continue. Finished cases are skipped unless their input, the prompts or the model changed. Commit `results/`: the report is rendered only from it. CI fails if a prompt changed since the results were recorded (`app/cli/eval_stale.py`); re-record to fix it, and update `recorded.json` if a model setting changed.

## Task 1.10 data

All synthetic, written before the first run ([ADR 0016](../docs/decisions/0016-eval-design.md)). After that, a label changes only if it is plainly wrong, with a line in `CHANGES.md`.

| File | Content |
|---|---|
| `kb.jsonl` | 61 passages of an invented cleaning and supplies business, one document each |
| `classification.jsonl` | 25 emails, 5 per category, with category and urgency |
| `retrieval.jsonl` | 20 emails with the passages that answer them; reported, never used for tuning |
| `retrieval_dev.jsonl` | 12 more, only for choosing the minimum vector similarity |
| `documents/` | 10 PDFs with `gold.json`; with the 5 in `api/app/fixtures/documents` they are the 15 document cases. Written by `python -m app.cli.make_eval_documents`. Four are scans of falling quality. |

Read the numbers with these limits:

- One person wrote the cases and the system.
- The hard classification cases were written knowing the keyword baseline's word lists, so they are harder for it than random mail.
- `invoice-5` (billed twice, plus a holiday question) is labelled `invoice`, because the knowledge base sends duplicate charges to accounts. `complaint` would also be defensible.
- The 5 fixture PDFs were used while the OCR was built. The 10 new ones were written without looking at the field parser.
- Small sets: one retrieval case is 5 points, one classification case within a category is 20.

## Task 2.22: CI gates

`gates.json` holds the floors ([ADR 0017](../docs/decisions/0017-eval-gates.md)). They run inside `pytest` with no model, network or key: the saved results in `results/` must keep their schema and meet the floors, and the keyword baseline and the hashing retrieval are run again. After a new recording that is better, raise the floor in the same PR. Saved model outputs cannot show a model getting worse.
