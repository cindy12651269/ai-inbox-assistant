# CLAUDE.md

Portfolio monorepo. `SPEC.md` is the definition of done: implement one task per PR and tick its box.

## Commands
- Backend tests: `cd api && pytest -q`
- Lint: `cd api && ruff check .`
- All checks (used by the Stop hook): `./scripts/check.sh`
- Local stack: `docker compose up`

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
