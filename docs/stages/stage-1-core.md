# Stage 1 — Core

**Milestone:** [Stage 1 Core](https://github.com/cindy12651269/ai-inbox-assistant/milestone/1) · **Project:** Stage 1 — Core: Gmail, AI Triage, Human Review, Documents, RAG, Eval

## Goal

Gmail intake → AI classification and drafts → human review → send, plus document extraction, RAG answers and contact memory. Everything is audited and measured on an eval set.

**Acceptance:** a new email reaches "pending draft" automatically with a full audit trail; the eval report renders as a table; tests cover the review state machine and the extraction schema.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 1.1 Monorepo, Docker Compose, CI | #5 | #1 (scaffold in c13b896) | Done |
| 1.2 Domain core | #6 | none (c13b896) | Done |
| 1.3 Gmail OAuth behind `MailProvider`; store messages | #7 | #3, #4 | Done |
| 1.4 LangGraph flow | #8 | | Todo |
| 1.5 Review API | #9 | | Todo |
| 1.6 PDF/scan extraction | #10 | | Todo |
| 1.7 RAG knowledge base | #11 | | Todo |
| 1.8 Long-term contact memory | #12 | | Todo |
| 1.9 Slack webhook | #13 | | Todo |
| 1.10 Eval set and report | #14 | | Todo |
| 1.11 Retries and fallback to human | #15 | | Todo |

Other Stage 1 issues:

| Issue | PR | Status |
|---|---|---|
| #48 [chore] Ignore Python packaging artifacts | #2 | Done |
| #49 [1.3 follow-up] Protect ingest rollback, venv-aware check script | #4 | Done |
| #50 [docs] Project tracking | this PR | In Progress |

## Dev log

### 2026-12-02 — Scaffold and domain core (c13b896, tasks 1.1 and 1.2)

Committed directly to `main` before the one-PR-per-task workflow started.

- Monorepo folders for all five entry points, `docker-compose.yml` with `pgvector/pgvector:pg16` and the API, and GitHub Actions CI (Python 3.12: `ruff check`, `ruff format --check`, `pytest`).
- `CLAUDE.md`, `SPEC.md`, the Stop hook and `scripts/check.sh`.
- Domain core in `api/app/domain/`, pure Python with no I/O:
  - `drafts.py`: review state machine. `pending → approved | edited | rejected`; only `approved` or `edited` can become `sent`; every transition returns an audit event.
  - `consent.py`: per-channel consent, opt-out, quiet hours (default 21:00–08:00, next allowed time computed) and frequency limits.
  - `pii.py`: masking of emails, phone numbers and ID numbers.
  - `extraction.py`: required fields, amount and date checks, confidence threshold → needs human review.
  - `mail.py`: the `MailProvider` protocol ([ADR 0001](../decisions/0001-mail-provider-interface.md)).
- 40 tests.
- The same day, `0089e37` added the Azure items (2.18b) and OCR backend options (1.6) to `SPEC.md`.

### 2026-12-02 — PR #1: mark task 1.1 done

CI passed on GitHub for the scaffold, so 1.1 was ticked in `SPEC.md`.

### 2026-12-02 — PR #2: ignore packaging artifacts (#48)

`pip install -e` creates `api/ai_inbox_api.egg-info/`. Added it, `build/` and `dist/` to `.gitignore`.

### 2026-12-03 — PR #3: Gmail provider, message storage, audit log (task 1.3)

**What shipped**
- `messages` and `audit_log` tables (SQLAlchemy 2), Alembic migration `0001`, and a test that runs `alembic upgrade head` and checks there is no drift from the models.
- `GmailProvider`:
  - desktop OAuth in test mode, with credentials read only from the environment
  - token in `api/.secrets/gmail_token.json`, gitignored, mode 0600
  - parses plain, multipart and HTML-only messages
- `FakeMailProvider` with 15 synthetic emails (3 each of quote, complaint, invoice, scheduling, other); `example.*` addresses and 555-01xx numbers only.
- `fetch_and_store`: dedup per org and provider, and exactly one audit row per fetch (`mail.fetch` or `mail.fetch_failed` with `stage=fetch|store`).
- CLIs: `gmail_auth`, `fetch`, `seed_demo`.
- An architecture test keeps provider `send()` reserved for the future send layer.

**Key design decisions**
- Unique key `(org_id, provider, provider_id)`, so ids from different providers never collide.
- Audit `payload` is free text and always PII-masked; internal ids and counters go in typed `refs` and are stored unmasked ([ADR 0002](../decisions/0002-typed-audit-refs-and-pii-masking.md)).
- Oversized or NUL-containing provider ids are rejected and listed in the audit row, never truncated. Sender and subject are truncated to the column limits, and NUL is stripped from text fields.
- Attachments are parsed but not stored yet (task 1.6).

**Issues the reviewer found, and the fixes** (four passes of the read-only `reviewer` subagent against SPEC 1.3). The PR names three as high severity: corrupted audit ids, storage errors without an audit row, and microsecond timestamps tripping the PII guard.

| Finding | Fix |
|---|---|
| PII masking corrupted about 9% of UUIDs in audited message ids (a UUID fragment can look like a phone number) | `51cd3a0`: `record()` gained a `refs` argument for internal ids, stored unmasked |
| A storage error during ingest left no audit row | `51cd3a0`: storage failures write `mail.fetch_failed` with `stage=store` and re-raise; an `IntegrityError` counts as a duplicate only if the row really exists |
| Gmail returns large text parts as `attachmentId` references, so those bodies came back empty | `51cd3a0`: such parts are downloaded through the attachments API |
| `org_id` was not validated before writing | `bb37048`: `org_id` must be a lowercase slug or UUID, checked before anything is fetched or written |
| Refs could carry PII unmasked | `bb37048`: `record()` refuses any refs string the masker would change, unless it is UUID-shaped, without echoing the value |
| Rejected provider ids were not visible in the audit trail | `bb37048`: rejected ids (masked, NUL-free, max 64 chars) are listed in the audit refs |
| Microsecond timestamps in `since` looked like phone numbers, so every real CLI fetch failed the PII guard | `14286e8`: typed refs. `datetime` and `UUID` values are serialized in `record()` (UTC ISO-8601 at whole seconds, UUIDs as strings), and only plain strings are inspected |
| If the `mail.fetch_failed` write itself failed, its error hid the original one | `14286e8`: the original error is re-raised with the audit error as its cause and in a note |

Tooling in the same PR: the Stop hook calls `"$CLAUDE_PROJECT_DIR/scripts/check.sh"` (the relative path failed from other directories), and `check.sh` runs `ruff format --check` like CI.

**Tests:** 126, all on SQLite with no network.

**Left as low-severity follow-ups:** the unprotected first rollback, `check.sh` not using the venv, migration not yet run on live Postgres, `.env.example` values. These were fixed in PR #4.

### 2026-12-03 — PR #4: task 1.3 follow-ups (#49)

- **Ingest failure path:** the rollback now runs inside the protected block. If the rollback raises (for example, the connection is gone), the original error is still re-raised with the rollback error as `__cause__`, and no audit write is attempted on a session in an unknown state. The rollback after a failed audit write is protected too. Two new tests, both of which fail on the previous code.
- **`scripts/check.sh`:**
  - prefers `api/.venv/bin/python` and `api/.venv/bin/ruff`
  - falls back to `ruff` on PATH, then to `python -m ruff`
  - fails if no ruff is found, so the Stop hook never silently skips lint
- **`.env.example`:** Gmail and demo settings.
- **Live Postgres check:** `docker compose up -d --build`, `alembic upgrade head`, then `seed_demo` twice:

  | Step | messages | audit_log |
  |---|---|---|
  | After migration | 0 | 0 |
  | `seed_demo` run 1 (`stored=15 duplicates=0`) | 15 | 1 |
  | `seed_demo` run 2 (`stored=0 duplicates=15`) | 15 | 2 |

**Tests:** 128.

## How to verify locally

```bash
./scripts/check.sh                      # ruff check, ruff format --check, pytest (128 tests at the end of 1.3)

docker compose up -d --build
docker compose exec api alembic upgrade head
cd api && export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox
python -m app.cli.seed_demo             # stored=15 duplicates=0
python -m app.cli.seed_demo             # stored=0 duplicates=15, one more audit_log row
```

Gmail itself needs an OAuth client in test mode; see the README. Tests never call Google.
