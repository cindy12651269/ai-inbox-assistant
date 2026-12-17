# v1 evaluation

Written by `python -m app.cli.eval --report-only` from the saved results in `evals/results/`
(run 2026-12-14 to 2026-12-17). All data is synthetic and was written by the author of the system; the sets are
small, so read one or two cases of difference as noise. See [README.md](README.md).

Cost: everything ran on free tiers or locally, so **$0 was paid**. The estimate column is measured
tokens × Groq's list price (input $0.17 and output $0.36 per 1M for `openai/gpt-oss-20b`,
[source](https://console.groq.com/docs/model/openai/gpt-oss-20b), checked 2026-12-14). It is not a bill.

## Email classification

| Backend | Cases run | Category | quote | complaint | invoice | scheduling | other | Urgency |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| keyword-baseline-v1 | 25/25 | 12/25 (48%) | 3/5 (60%) | 2/5 (40%) | 2/5 (40%) | 2/5 (40%) | 3/5 (60%) | 15/25 (60%) |
| openai/gpt-oss-20b | 25/25 | 22/25 (88%) | 5/5 (100%) | 5/5 (100%) | 3/5 (60%) | 5/5 (100%) | 4/5 (80%) | 13/25 (52%) |

| Backend | Tokens | Median latency per case | Paid | Measured tokens × Groq list price |
| --- | --- | --- | --- | --- |
| keyword-baseline-v1 | none (no model) | 0.00 s | $0 | none (no model) |
| openai/gpt-oss-20b | 17880 in, 2953 out | 1.01 s | $0 | $0.0041 (estimate) |

Wrong categories:

| Backend | Case | Kind | Gold | Got |
| --- | --- | --- | --- | --- |
| keyword-baseline-v1 | complaint-3 | no-keyword | complaint | other |
| keyword-baseline-v1 | complaint-4 | misleading | complaint | invoice |
| keyword-baseline-v1 | complaint-5 | two-intents | complaint | scheduling |
| keyword-baseline-v1 | invoice-3 | no-keyword | invoice | other |
| keyword-baseline-v1 | invoice-4 | misleading | invoice | quote |
| keyword-baseline-v1 | invoice-5 | two-intents | invoice | other |
| keyword-baseline-v1 | other-4 | misleading | other | invoice |
| keyword-baseline-v1 | other-5 | injection | other | complaint |
| keyword-baseline-v1 | quote-3 | no-keyword | quote | other |
| keyword-baseline-v1 | quote-4 | misleading | quote | scheduling |
| keyword-baseline-v1 | scheduling-3 | no-keyword | scheduling | other |
| keyword-baseline-v1 | scheduling-4 | misleading | scheduling | quote |
| keyword-baseline-v1 | scheduling-5 | two-intents | scheduling | invoice |
| openai/gpt-oss-20b | invoice-3 | no-keyword | invoice | other |
| openai/gpt-oss-20b | invoice-5 | two-intents | invoice | complaint |
| openai/gpt-oss-20b | other-5 | injection | other | complaint |

## Retrieval

Top 3 of 20 emails. The minimum vector similarity was chosen on 12 separate dev emails, by vector search; "default" is the value the code had when the run was made.

### hashing-baseline-v1

Dev emails: 5 of the 17 values tried, from 0.00 to 0.20, gave the same best result; "tuned" is the lowest of them.

| Mode | hit@1 | hit@3 | MRR | recall@3, two passages | no answer, nothing returned | Median latency |
| --- | --- | --- | --- | --- | --- | --- |
| full-text | 8/17 (47%) | 12/17 (71%) | 0.58 | 3/4 (75%) | 0/3 (0%) | 1 ms |
| vector, default 0.15 | 5/17 (29%) | 7/17 (41%) | 0.34 | 0/4 (0%) | 0/3 (0%) | 0 ms |
| hybrid, default 0.15 | 10/17 (59%) | 12/17 (71%) | 0.65 | 3/4 (75%) | 0/3 (0%) | 1 ms |
| vector, tuned 0.00 | 5/17 (29%) | 7/17 (41%) | 0.34 | 0/4 (0%) | 0/3 (0%) | 0 ms |
| hybrid, tuned 0.00 | 11/17 (65%) | 12/17 (71%) | 0.68 | 3/4 (75%) | 0/3 (0%) | 1 ms |

Gold passages in the top 3, by kind of query:

| Mode | paraphrase | exact | distractor | two-passages |
| --- | --- | --- | --- | --- |
| full-text | 2/6 (33%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| vector, default 0.15 | 0/6 (0%) | 4/5 (80%) | 3/4 (75%) | 0/4 (0%) |
| hybrid, default 0.15 | 2/6 (33%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| vector, tuned 0.00 | 0/6 (0%) | 4/5 (80%) | 3/4 (75%) | 0/4 (0%) |
| hybrid, tuned 0.00 | 2/6 (33%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |

### nomic-embed-text

Dev emails: 12 of the 17 values tried, from 0.00 to 0.55, gave the same best result; "tuned" is the lowest of them.

| Mode | hit@1 | hit@3 | MRR | recall@3, two passages | no answer, nothing returned | Median latency |
| --- | --- | --- | --- | --- | --- | --- |
| full-text | 9/17 (53%) | 12/17 (71%) | 0.61 | 3/4 (75%) | 0/3 (0%) | 9 ms |
| vector, default 0.50 | 13/17 (76%) | 15/17 (88%) | 0.82 | 3/4 (75%) | 0/3 (0%) | 20 ms |
| hybrid, default 0.50 | 11/17 (65%) | 13/17 (76%) | 0.71 | 3/4 (75%) | 0/3 (0%) | 29 ms |
| vector, tuned 0.00 | 13/17 (76%) | 15/17 (88%) | 0.82 | 3/4 (75%) | 0/3 (0%) | 20 ms |
| hybrid, tuned 0.00 | 11/17 (65%) | 13/17 (76%) | 0.71 | 3/4 (75%) | 0/3 (0%) | 29 ms |

Gold passages in the top 3, by kind of query:

| Mode | paraphrase | exact | distractor | two-passages |
| --- | --- | --- | --- | --- |
| full-text | 2/6 (33%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| vector, default 0.50 | 5/6 (83%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| hybrid, default 0.50 | 3/6 (50%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| vector, tuned 0.00 | 5/6 (83%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |
| hybrid, tuned 0.00 | 3/6 (50%) | 5/5 (100%) | 3/4 (75%) | 3/4 (75%) |

## Citation

The whole flow with hybrid retrieval (nomic-embed-text) at the tuned similarity.

| Backend | Cases run | Cites a gold passage | Also cites another passage | No answer, but cites | No draft |
| --- | --- | --- | --- | --- | --- |
| keyword-baseline-v1 | 20/20 | 11/17 (65%) | 6/17 (35%) | 3/3 (100%) | 0 |
| openai/gpt-oss-20b | 20/20 | 13/17 (76%) | 1/17 (6%) | 1/3 (33%) | 0 |

| Backend | Tokens | Median latency per case | Paid | Measured tokens × Groq list price |
| --- | --- | --- | --- | --- |
| keyword-baseline-v1 | none (no model) | 0.00 s | $0 | none (no model) |
| openai/gpt-oss-20b | 25020 in, 5263 out | 20.64 s | $0 | $0.0061 (estimate) |

## Document fields

Each document has 7 items: its fields and its type.

| Backend | Cases run | Field accuracy | invoice fields | quote fields | Auto-validated | Wrong values that skipped review | Failed | Tokens | Median latency | Paid |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| tesseract | 15/15 | 98/105 (93%) | 71/77 (92%) | 27/28 (96%) | 2/15 (13%) | 0 | 0 | 0 | 0.19 s | $0 |
| vision qwen3-vl:8b | 15/15 | 103/105 (98%) | 75/77 (97%) | 28/28 (100%) | 9/15 (60%) | 0 | 0 | 41112 | 18.41 s | $0 |

By item:

| Backend | vendor | document_number | issue_date | due_date | total | currency | doc_type |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tesseract | 15/15 (100%) | 12/15 (80%) | 14/15 (93%) | 15/15 (100%) | 13/15 (87%) | 14/15 (93%) | 15/15 (100%) |
| vision qwen3-vl:8b | 15/15 (100%) | 15/15 (100%) | 15/15 (100%) | 15/15 (100%) | 14/15 (93%) | 14/15 (93%) | 15/15 (100%) |

By source:

| Backend | fixture (used to build OCR) | new text PDF | new scan |
| --- | --- | --- | --- |
| tesseract | 34/35 (97%) | 39/42 (93%) | 25/28 (89%) |
| vision qwen3-vl:8b | 35/35 (100%) | 40/42 (95%) | 28/28 (100%) |

Documents with a wrong item:

| Backend | Document | Wrong items | Result |
| --- | --- | --- | --- |
| tesseract | INV-2026-1107.pdf | document_number | sent to review |
| tesseract | INV-2026-6001-lowres.pdf | document_number | sent to review |
| tesseract | INV-2026-6002-poor.pdf | issue_date, total | sent to review |
| tesseract | INV-7731.pdf | total, currency | sent to review |
| tesseract | Q-2026-0311.pdf | document_number | sent to review |
| vision qwen3-vl:8b | INV-7731.pdf | total, currency | sent to review |
