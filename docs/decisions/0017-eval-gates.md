# 0017 — CI gates on saved eval results and the offline baselines

- **Status:** Accepted (floors proposed, see Consequences)
- **Date:** 2026-12-15, task 2.22 (#84)
- **Builds on:** [ADR 0016](0016-eval-design.md)

## Context

The eval is real, but nothing stops a later change from making it worse. CI has no model key and must not call Groq, Ollama or any networked model.

## Decision

- **Gates are floors in `evals/gates.json`** (`min`, and `max` for things that must stay at 0), on flat counts such as `classification/keyword-baseline-v1/category:invoice`. `app.domain.eval_gates` scores the files in `evals/results/` and compares; it is pure.
- **Two sources, both offline, both in the normal `pytest` run** (under a second):
  1. the saved results, so a bad re-recording or a broken schema fails (`Result` forbids extra fields);
  2. the baselines run again on the committed cases: the keyword baseline for classification, and the hashing embedder for retrieval (that one on the CI Postgres, in `test_postgres_eval.py`). A code change that worsens them fails.
- **Floors are the first real baseline minus one case** (urgency: two; MRR: 0.05), because one case in a category of 5 is 20 points and the sets are small. Wrong values that skip review and failed documents have a ceiling of 0.
- **A gated score that is missing fails**, so deleting a result cannot pass.
- **Not gated:** the citation numbers of `openai/gpt-oss-20b` (4 cases are still to run), latency, tokens and cost.

## Consequences

- Saved model outputs do not show a model getting worse; only a new recording does, by a person running the eval. The README says so.
- A deliberate improvement passes; to keep it from slipping back, raise the floor in `gates.json` in the same PR.
- Added in #104: **a prompt or model setting that changes without a new recording fails CI.** `app.cli.eval_stale` recomputes each classification and citation fingerprint from the current prompts, cases and knowledge base, with the settings in `evals/recorded.json` (reasoning effort, output limit, provider of each recorded model), and compares it with the saved one. No model call. To pass after a deliberate change, re-record (`python -m app.cli.eval`) and commit `results/`; if the settings of a model change, update `recorded.json` in the same PR. Not covered: the vision prompt of the documents suite (its fingerprint never included it).
- The flaky render-timeout test is fixed in #107.
- The floors were chosen by the implementer from the 2026-12-14 run. #84 asks for them to be approved before use; the PR asks for that.
