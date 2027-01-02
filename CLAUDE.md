# CLAUDE.md

Portfolio monorepo. `SPEC.md` is the definition of done: implement one task per PR and tick its box.

## Commands
- Backend tests: `cd api && pytest -q` (with Postgres, and in half the time: README, "Run it locally")
- Lint: `cd api && ruff check .`
- All checks (used by the Stop hook): `./scripts/check.sh`
- Local stack: `docker compose up`

## Workflow (every task)
- Start from the task's GitHub issue (number next to it in `SPEC.md`); move it to In Progress in its stage Project.
- Branch `task/<id>-<slug>`; PR body includes `Closes #<issue>` (use `.github/pull_request_template.md`).
- Same PR: tick `SPEC.md`, update `docs/stages/stage-N-*.md` (task table + dev log), add an ADR in `docs/decisions/` for any design decision.
- Low-severity reviewer findings go into ONE `type:follow-up` issue per task, as a checklist titled `[<task id> follow-up] <theme>`. If it already exists, add items to it; never open one issue per finding.
- Risk tiers: tasks touching sending, auth, billing, data deletion or migrations need the plan reviewed by Cindy before approval; other tasks proceed after a brief plan.

## Conventions
- Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2. Pure business rules live in `api/app/domain/` with no I/O.
- Every new rule gets a unit test in `api/tests/`.
- Every LLM call and state change writes an audit record; never log raw PII (use `domain.pii.mask`).
- Outbound messages go through the send layer, which checks consent and draft approval first.
- Synthetic data only.

## Gotchas
- Gmail runs in OAuth test mode; the demo account uses preloaded data, not a live mailbox.
- Twilio is a trial account: only verified numbers, limited minutes.
- Never commit `.env`.
