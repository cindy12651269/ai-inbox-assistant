# ADR 0028: Usage dashboard

Date: 2026-12-29. Task 2.4 (#19).

## Context

A signed-in member should see how much their org used in a month and how good the models are. The
numbers exist: `usage` (messages counted against the cap), `audit_log` (model, tokens and cost of
each model call) and the saved eval results in `evals/`.

## Decision

- One read-only endpoint, `GET /usage?month=YYYY-MM`, for any member. One UTC month per request.
  Not mounted in the public demo.
- A model call is an `llm.call` or `embedding.call` audit row. SQL adds them up per day, model and
  kind; no payload text is read out. A failed call is one with `valid=false`: an error, or output
  that could not be used.
- Unknown stays unknown. A sum covers the known values, and the calls without one are counted
  beside it; with none known the sum is null.
- "Free" is what was recorded: the model has a known cost and none above 0. The local and baseline
  providers record 0; a paid model without configured prices records null and is shown as unknown.
- The API image is built from `api/` and has no `evals/`. `python -m app.cli.eval_summary` writes
  the main numbers to `api/app/fixtures/eval_summary.json`, which is committed and packaged. A test
  fails when it differs from the saved results. Changing the Docker build context, or copying the
  result files into `api/`, would ship more for the same page.

## Consequences

- No migration and no grant change.
- The cap shown for a past month is that of the plan the org has now.
- The eval numbers describe the synthetic test set, not the org's mail, and change only when a new
  recording is committed and the copy is written again.
