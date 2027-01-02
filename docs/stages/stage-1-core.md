# Stage 1 — Core

**Milestone:** v1 and v2 (see [`SPEC.md`](../../SPEC.md)) · **Project:** Stage 1 — Core: Gmail, AI Triage, Human Review, Documents, RAG, Eval

## Goal

Gmail intake → AI classification and drafts → human review → send, plus document extraction, RAG answers and contact memory. Everything is audited and measured on an eval set.

**Acceptance:** a new email reaches "pending draft" automatically with a full audit trail; the eval report renders as a table; tests cover the review state machine and the extraction schema.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 1.1 Monorepo, Docker Compose, CI | #5 | #1 (scaffold in c13b896) | Done |
| 1.2 Domain core | #6 | none (c13b896) | Done |
| 1.3 Gmail OAuth behind `MailProvider`; store messages | #7 | #3, #4 | Done |
| 1.4 LangGraph flow | #8 | #53 | Done |
| 1.5 Review API and send layer | #9 | #65 | Done |
| 1.6 PDF/scan extraction (1.6a in two PRs, then 1.6b) | #10 | #69, #70, #72 | Done |
| 1.7 RAG knowledge base (in three PRs, after CI setup) | #11 | #78, #80, #81 | Done |
| 1.8 Long-term contact memory (3 PRs) | #12 | #111, #112, #113 | Done |
| 1.9 Slack webhook (2 PRs) | #13 | #119 (tasks), part 2 (notify) | Done |
| 1.10 v1 evaluation | #14 | #14 closed 2026-12-17; citation run finished (20/20) | Done |
| 1.11 Retries and fallback to human | #15 | #109 (triage flow), #110 (extraction) | Done |

Other Stage 1 issues:

| Issue | PR | Status |
|---|---|---|
| #48 [chore] Ignore Python packaging artifacts | #2 | Done |
| #49 [1.3 follow-up] Protect ingest rollback, venv-aware check script | #4 | Done |
| #50 [docs] Project tracking | #51 | Done |
| #60 [1.4 follow-up] Triage hardening (consolidates #52, #54–#59) | #63 | Done |
| #66 [1.5 follow-up] Send layer hardening | #121 (deadline), #122 (thread fallback), backfill | Done: real-send check run 2026-12-21; consent re-check moved to 2.9 (#24) |
| #127 [1.5 follow-up] Verify thread fallback live | body normalization fix, live runbook | Done: both live runs passed 2026-12-22 |
| #68 [1.6a follow-up] Document extraction hardening | #75, #76, #77 | Done |
| #71 [1.6b follow-up] OCR eval and Tesseract title lines | | Done (leftovers in #117) |
| #117 [1.6b follow-up v2] Vision latency and backend cross-check | | In progress: A `think: false` (PR #129, merged), B wider sample (PR #131, merged), C cross-check (this PR, ADR 0024) |
| #79 [1.7 follow-up] Knowledge base masking | | Todo |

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

### 2026-12-07 — PR #53: LangGraph triage flow (task 1.4, #8)

**What shipped**
- LangGraph flow in `app/flow/`: classify → urgency → retrieve (contact memory + KB) → draft → guardrail → human_review, plus a `needs_human` exit.
- Strict Pydantic outputs (`app/domain/triage.py`): `Classification` (quote, complaint, invoice, scheduling, other, with confidence), `Urgency` (low, normal, high, urgent) and `DraftReply` (body plus `cited_passage_ids`). Unknown keys are rejected.
- Guardrail (`app/domain/guardrail.py`, pure). It flags:
  - commitments
  - amounts
  - sensitive data
  - citations of passages that were not retrieved
  - drafts that cite nothing although passages were retrieved

  Flags and reasons are stored on the draft, and `auto_send_allowed` is true only with no flags.
- `LLMProvider` protocol with three implementations, chosen by `LLM_PROVIDER`:
  - `openai`: Chat Completions with strict JSON-schema structured outputs
  - `ollama`: `/api/chat` with a JSON-schema `format`
  - unset or `baseline`: `KeywordLLM` (`keyword-baseline-v1`), an **offline keyword baseline, not a model**, for the demo, tests and the eval baseline
- `KnowledgeBase` and `ContactMemory` protocols with stubs, until tasks 1.7 and 1.8 land.
- `drafts` table (one per message) and `messages.triage_status` (`new` / `drafted` / `needs_human`), in Alembic migration `0002`.
- `services/triage.py`: `triage_message` and `triage_new`. CLI `python -m app.cli.triage`; `seed_demo` and `fetch` now triage new messages by default (`--no-triage` to skip).

**Key design decisions** ([ADR 0005](../decisions/0005-triage-flow.md))
- The LLM returns text, and the flow validates it. Invalid output ends at `needs_human` with no draft, and its audit row holds only the error locations and types, never the model's text.
- Graph nodes do no database I/O. They buffer audit entries, and the service commits the draft, the message status and all audit rows together.
- On an exception, the service rolls back, still writes the buffered `llm.call` rows plus `triage.failed`, and the message stays `new`.
- The human-review pause is the persisted pending draft. LangGraph `interrupt` plus durable checkpoints wait for 2.6.

**Audit trail per email** (all with actor `agent:triage`):
- 3 `llm.call` rows, each with model, tokens, cost, latency, step and validity
- `triage.retrieve`, with passage and memory ids
- `draft.guardrail`, with flags
- `draft.create`, with draft id, `new → drafted` and the cited passage ids

On the seed inbox, all 15 emails reach a pending draft. The keyword baseline gets all 15 categories right only because its keywords were written against those emails.

**LLM providers** (added before merge, at the user's request)
- Settings: `LLM_PROVIDER`, `OPENAI_API_KEY`, `OPENAI_MODEL`, optional `OPENAI_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_BASE_URL` and `LLM_TIMEOUT_SECONDS`. They come from the environment only; the code never reads `.env`.
- No default model names, so nothing goes stale. A provider that is selected but missing settings raises `LLMConfigError`, naming the settings, never their values. It never falls back to the baseline.
- `app/llm/schema.py` turns each Pydantic model into a closed schema for structured outputs: refs inlined, all properties required, no extra keys. The flow still validates the reply against the full model.
- Audit rows take the model, token counts and latency from the real response.
  - OpenAI cost is computed from `OPENAI_INPUT_USD_PER_MTOK` and `OPENAI_OUTPUT_USD_PER_MTOK`. Without them, cost is null (unknown), never zero.
  - Ollama cost is 0, because it runs on local hardware.
- The OpenAI SDK's automatic retries are off (`max_retries=0`), so every billed call has exactly one `llm.call` row.
- Tests run the real SDK and HTTP code against mock transports (`httpx2.MockTransport` for the OpenAI SDK, `httpx.MockTransport` for Ollama). An autouse fixture clears LLM environment variables and makes every socket connection fail.
- This covers part of SPEC 2.12. The Claude adapter and the optional Azure OpenAI one remain there.
- The adapters are verified only against mocked HTTP. No real API call has been made yet.

**Retry stays in 1.11.** Retry once on timeout or invalid output, then send the message to a human, was proposed for this PR. It stays in task 1.11 (#15): `SPEC.md` defines it there, #8 lists it as out of scope, and one task per PR is the rule. The user agreed. Until then, invalid output goes straight to `needs_human`, and a timeout writes `triage.failed` and leaves the message `new`.

**Issues the reviewer found, and the fixes**

Pass 1 (read-only `reviewer` subagent, against SPEC 1.4 and the acceptance criteria in #8):

| Finding | Severity | Fix |
|---|---|---|
| Guardrail missed curly apostrophes (`We’ll`), "we're sending", "you'll receive", weekday and next-week promises, a currency symbol after the number, "percent" and spelled-out amounts | Medium | Patterns widened; 11 new guardrail cases |
| An LLM call that raised left no `llm.call` row | Medium | It is audited with `valid=false`, the error type, the model and the latency before the error propagates |
| `triage_new` stopped at the first failing message, so one message that always fails blocked the whole org | Medium | Failures are reported as `failed` and the loop moves on; the message stays `new` |
| A retrieved passage or memory id that looks like PII (e.g. `doc-20261207`) made the audit write fail and lost the run's whole trail | Medium | Ids must pass `ids.is_valid_ref_id`; others are dropped and counted in `triage.retrieve` |
| A draft could cite nothing while passages were retrieved | Medium | New `no_citation` guardrail flag |
| Concurrent runs on one message both call the LLM (the unique constraint still stops a second draft) | Low | Follow-up #60 |

Tests also stopped relying on the order of audit rows written in one transaction, because their timestamps can tie.

Pass 2 (full PR diff, including the providers): no high-severity findings and no design changes.

| Finding | Severity | Fix |
|---|---|---|
| Guardrail missed dated commitments and bare amounts: "confirmed for 14 March at 10:00", "ships tomorrow", "9am", "balance is 1,250.00". A test even treated "booked for 2026-12-09" as clean | Medium | Dates (ISO, d/m, day and month names), clock times, confirmed/booked/scheduled/reserved and today/tomorrow/tonight raise `commitment`. Decimal amounts and "total/balance/fee/cost/due … number" raise `amount`. 10 new cases; that test now expects a flag |
| Provider settings set but `LLM_PROVIDER` unset quietly uses the baseline | Low | Follow-up #60 |
| An OpenAI response without `usage` is recorded as 0 tokens and $0 | Low | Follow-up #60 |
| A draft made with no retrieved passages raises no flag | Low | Follow-up #60 |

Pass 3 (after the pass-2 fix): no high-severity findings.

| Finding | Severity | Fix |
|---|---|---|
| Still missed "11 a.m.", a bare weekday, "the 14th", "this Friday afternoon", "within two days", "at 10" | Medium | All added to the date/time rule |
| A bare amount was caught only after a few exact link words, so "the total was 315", "Total = 315" and "your quote is 450" were missed | Medium | Design simplified: **any digit in a draft now raises `amount`**. Three rounds kept finding new ways to write a price, so a growing phrase list was replaced by a rule that wording can't get around |
| Spelled-out amounts missed 13–19 and "million" | Medium | Words added |
| A date reason was hidden when a promise phrase also matched; date matches were echoed (a date of birth could reach the audit trail); "1.250,00" and "1.5k" were missed | Low | Fixed in the same change: both reasons are kept, date and bare-number reasons are never echoed, and the any-digit rule covers the formats |

While testing that change, a 5000-character body like "1,1,1,…" took 355 ms to check. A bounded repeat brings it to 8 ms, and a worst-case timing test now checks it.

Pass 4: **no high or medium findings.** The lows were filed as follow-ups:

| Finding | Follow-up |
|---|---|
| Spelled-out amounts with no digit and no currency ("it's three hundred"), commitments with no digit and no promise phrase ("arrive at noon"), and number characters `\d` misses ("¹⁵⁰"). Low only because nothing auto-sends yet | #60 |
| The "$250" reason shows "$2"; a separator-grouped long number could be echoed into a reason | #60 |
| The spelled-out amount pattern is quadratic on long word runs, with no timing test for that case | #60 |

On the seed inbox the baseline's replies still raise no flags, because they contain no numbers, dates or promises.

**Tests:** 260 (up from 128 at the end of 1.3), using a scripted fake LLM and mocked provider HTTP on SQLite, with no network. A new architecture test keeps provider SDKs out of `domain`, `flow`, `retrieval` and `services`. As a mutation check, sending invalid output on to the next step makes 6 flow tests fail.

**Live Postgres check** (`docker compose up -d --build`, local `pgvector/pgvector:pg16`):

| Step | Result |
|---|---|
| Before | Revision `0001`; 15 messages and 2 `audit_log` rows from the PR #4 check |
| `alembic upgrade head` | `0001 → 0002`; all 15 existing messages backfilled to `triage_status = new` |
| `seed_demo` (offline baseline) | `stored=0 duplicates=15`, then `triaged=15 drafted=15 needs_human=0 failed=0` |
| Audit rows | `llm.call` 45 (all with model and latency), `triage.retrieve` 15, `draft.guardrail` 15, `draft.create` 15, plus 1 new `mail.fetch` (3 in total) |
| Drafts | 15 `pending`, 12 with citations, no guardrail flags (the baseline's replies are generic) |
| `alembic downgrade -1` | Back to `0001`; `drafts`, `triage_status` and its index removed; messages kept |
| `alembic upgrade head` again | `0002 (head)`; `drafts` recreated, 15 messages at `new` |
| Model vs live schema | `compare_metadata` drift: `[]` |

### 2026-12-07 — PR #63: triage hardening (#60, follow-ups from 1.4)

Resolves every item of #60 (was #52, #54–#59). Design in [ADR 0006](../decisions/0006-triage-hardening.md); ADR 0005 is marked amended.

**What shipped**
- **Claim before triage.** `triage_message` moves the message `new → processing` with one conditional UPDATE and commits a `triage.claim` row before any LLM call.
  - The run that loses commits `triage.skipped` (`already_claimed`, `already_triaged` or `lost_claim_race`) and makes no LLM call.
  - Migration `0003` adds `messages.triage_claimed_at`. A claim older than the lease (from `LLM_TIMEOUT_SECONDS`, at least 10 min) is taken over, so a crashed run cannot block a message.
  - Storing the outcome and releasing on failure both check the claim. A run that was taken over raises `ClaimLostError` and stores nothing.
- **Provider must be explicit.** `OPENAI_MODEL` or `OLLAMA_MODEL` set without `LLM_PROVIDER` is an `LLMConfigError`; a key or base URL alone is not. Blank and whitespace-only values count as unset, so `.env.example` as shipped gives the baseline. The CLIs print `error: …` (exit 1), and the baseline line says `LLM_PROVIDER=baseline` or `no LLM provider configured`.
- **Unknown usage is null.** OpenAI without `usage`, or Ollama without counts, stores tokens (and OpenAI cost) as null, never 0.
- **Guardrail** (no rule loosened):
  - `no_sources` and `restricted_category` (quote, invoice) flags
  - NFKC plus a Unicode numeric check (`¹⁵⁰`, `½`, `Ⅻ`)
  - spelled-out numbers
  - future tense + action verb ("will arrive", "will be returned")
  - noon / midday / fortnight / end of business / in full …
  - whole amounts in reasons ("$250"), never anything `pii.mask` would hide
  - number-word repeat bounded to 8

On the seed inbox with the keyword baseline, all 15 emails still reach a pending draft. 7 of 15 are eligible for auto-send, down from 15. The flags are `restricted_category` 6, `no_sources` 3 and `commitment` 3, which is the intended over-flagging.

**Issues the reviewer found, and the fixes** (one pass of the read-only `reviewer` subagent on the full diff; no high findings)

| Finding | Severity | Fix |
|---|---|---|
| The lease was a fixed 10 min, so with a raised `LLM_TIMEOUT_SECONDS` a slow but live run could be taken over and both runs would call the LLM | Medium | Lease is `FlowDeps.claim_lease = claim_lease_for(LLM_TIMEOUT_SECONDS)`: twice the worst case plus a minute, at least 10 min. Tested with a 300 s timeout |
| Reasons could echo a phone or ID-sized number ("tomorrow at 4155550134", "$4155550134"); reasons are stored unmasked on the draft | Medium | Echo only with at most 7 digits and when masking the match with 24 characters of context changes nothing. 6 new cases |
| The race test serialized on `session.get`, so a check-then-act claim would also pass | Low | New test: both sessions load the message as `new`, then race `_claim` itself; exactly one wins |
| Three new rules (noon/midday, in full) were only hit by bodies that other rules also caught | Low | Bodies that only the target rule catches |
| `triage.skipped` said `already_triaged` when the winner had failed and released the message back to `new` | Low | Reason `lost_claim_race` |
| If the cleanup audit write failed, the claim stayed held until the lease and no `triage.failed` was written (before this PR the message stayed `new`) | Low | Fallback minimal cleanup: release plus `triage.failed` with `audit_incomplete` |

Second pass on the fixes: all six confirmed, no high findings.

| Finding | Severity | Fix |
|---|---|---|
| `pii.mask` did not mask phones with Unicode dashes, `/` or `·` ("415–555–0134"): raw in audit payloads, no `sensitive_data` flag, area code echoed in a reason. Predates this PR | Medium | Those separators (up to three between digits) added to the phone pattern. The echo check treats any punctuation as a separator |
| The minimal cleanup dropped every buffered `llm.call` row, not just the one that failed | Low | Each entry is written in a savepoint; only the failing ones are dropped and counted (`audit_entries_dropped`) |
| `LLM_TIMEOUT_SECONDS=inf`, `nan` or `1e10` crashed the lease computation | Low | Must be finite and at most 3600 |
| "Twice the worst case" overstated the lease, since the timeout is per HTTP phase | Low | Docstring and ADR reworded |
| An email that runs past the 24-character echo window could leak a character | Low | Window widened to whole tokens |

All findings from both passes were fixed in this PR, so there is no `[60 follow-up]` issue. Noted, not changed: `pii.mask` is quadratic on long digit runs (about 25 ms at the 5000-character draft cap, within the time budget). It predates this PR.

**Tests:** 369 (up from 260), fake LLM and mock transports, no network. New tests:
- two concurrent-triage tests on file-backed SQLite with `BEGIN IMMEDIATE`: the full run (5 rounds) and the bare claim
- the provider-intent matrix, including all `.env.example` keys blank
- null usage, both in unit tests and through the flow
- every #57 wording
- worst-case timing for number-word runs and each new rule, under 0.1 s each

### 2026-12-09 — PR #65: Review API and send layer (task 1.5, #9)

**What shipped**
- **Draft state machine** (`domain/drafts.py`, pure):
  - States: `pending → approved | edited | rejected`, `→ sending → sent | send_failed | send_unknown`.
  - `send_failed` (a definite refusal) may be retried by a reviewer. `send_unknown` (ambiguous) never can be directly.
  - Only `reviewer:*` actors may approve, edit, reject, claim a send or resolve one as not sent.
  - Approval stores a SHA-256 of the body, and a claim refuses a mismatch.
  - Every allowed and forbidden (state, action) pair is tested.
- **Review API** (`app/api/drafts.py`):
  - List by status: org-scoped, keyset-paginated.
  - Get one draft with its email, guardrail flags and reasons, cited passages and acks.
  - Approve, edit-and-approve, reject with a reason, send, reconcile, resolve-send.
- **Guardrail acknowledgement.**
  - Approving a flagged draft needs every flag acknowledged.
  - An edit re-runs the guardrail; the 422 lists the flags, new ones included.
  - Who acknowledged what, against which body hash, is stored and audited.
- **Optimistic locking** (`drafts.version`). Two reviewers: one wins, the other gets 409. A repeated approve or edit is a 200 no-op.
- **Identity.** Required on every endpoint and failing closed. Since 2.2 it is a Supabase sign-in ([ADR 0025](../decisions/0025-tenant-isolation.md)).
- **Org scoping.** Every query filters `org_id`; another org's draft is 404.
- **Send layer** (`app/send/`, the only caller of `provider.send`, enforced by the architecture test):
  - Consent is checked at send time, with the recipient's contact row locked. Missing or revoked consent, or an opt-out, blocks. Quiet hours and frequency limits defer, with the status unchanged.
  - The claim is atomic (a conditional UPDATE) and committed before the provider call.
  - One stable `Message-ID` per draft across attempts, and `find_sent` before any re-claim.
  - Reconcile never resends. `resolve-send(not_sent)` is allowed only after the lease and a `find_sent` miss.
  - A success that arrives after reconcile is still stored.
  - The recipient always comes from the original message. Replies go in the original thread.
- **Data.**
  - `contacts` table: the consent source, seeded by `seed_demo` with one sender without consent and one opted out.
  - `messages.rfc_message_id`.
  - Migration `0004` with a status CHECK constraint and backfill. Its downgrade refuses while drafts are `sending`, `send_failed` or `send_unknown`.
- **Gmail.**
  - `send` and `find_sent` (`rfc822msgid:`). HTTP 4xx other than 408 becomes `SendRejected`; 408, 5xx and timeouts are ambiguous.
  - 60 s HTTP timeout.
  - `gmail_auth --check` prints only the granted scopes; consent uses `prompt=consent`.
- **Bounded masking.** Free text in audit rows is cut to 2,000 chars before `pii.mask`, never mid-token or mid-number. Refs are refused over 255 chars. The guardrail refuses bodies over 5,000.

**Key design decisions** ([ADR 0007](../decisions/0007-review-api-and-send-layer.md)): the states and retry rule, one Message-ID per draft with reconcile and resolve, the approval hash, optimistic locking, the per-recipient lock, the reviewer identity, contacts as the consent source, and the `pii.mask` input caps. It also records two remaining risks: search lag longer than the lease, and Gmail rewriting the Message-ID.

**Property-based test.** A Hypothesis `RuleBasedStateMachine` runs random approve / edit / reject / send / retry / reconcile / resolve / consent / clock / provider-failure / crash / tamper steps, with a random search lag below the lease. It checks invariants A, B and C after every step. It catches each of four injected bugs:
- no consent check
- resolve at any time
- `find_sent` that never finds anything
- unknown outcomes treated as definite failures

**Issues the reviewer found, and the fixes** (two passes of the read-only `reviewer` subagent):

| Finding | Severity | Fix |
|---|---|---|
| A provider success that arrived after reconcile had marked the draft `send_unknown` was dropped. With search lag or a rewritten Message-ID, a later resolve and retry could send twice | Medium | The late success confirms the draft as `sent`. No transaction is held during the provider call. `SEND_LEASE_SECONDS` ≥ 300, and Gmail calls time out after 60 s |
| Concurrent sends of two different drafts to one recipient could both pass the frequency check | Medium | The contact row is locked (`FOR UPDATE`) until the claim commits. The Postgres test passes 10/10 with the lock and fails 10/10 without it |
| An all-digit provider message id made the audit write fail after a real send, so the draft could never be settled | Low | Provider ids go in the masked payload, not typed refs |
| `drafts.send_error` stored raw exception text, which the API returned | Low | Masked and bounded before it is stored |
| The late-success audit row named the wrong starting state and version | Low | The row records the real transition (`send_unknown → sent`) |

Everything else the reviewer checked held, including (A), the flag acks, the version lock, the identity fail-closed, org isolation, recipient isolation, 408 handling and the downgrade refusal.

**Live Postgres** (compose `db`, which was at 0002):

| Step | Result |
|---|---|
| `alembic upgrade head` | 0002 → 0003 → 0004, no errors |
| Round trip 0003 (`downgrade 0002`, `upgrade 0003`) | OK |
| Round trip 0004 (`downgrade 0003`, `upgrade head`) | OK |
| Schema drift (models vs Postgres) | none |
| CHECK constraint | `ck_drafts_status_valid` with the 8 states |
| Downgrade with a `sending` draft (scratch database) | refused: `cannot downgrade 0004: … (sending=1)`, schema and row unchanged |
| `seed_demo` | `stored=0 duplicates=15`, `contacts=15`, `triaged=15 drafted=15` |
| Concurrent claim races (`TEST_DATABASE_URL`) | 30/30 passed: 10 same-draft sends (one sent, one 409), 10 approve-vs-reject, 10 two-draft frequency races |
| HTTP smoke test (uvicorn, fake provider) | consented: 200 `sent`; no consent: 409 `blocked`; opted out: 409 `blocked`; contact in local night: 202 `deferred`; second send: 409 |

The 15 demo messages were stored before 0004, so they have no `rfc_message_id`. Their replies thread by `threadId` only.

**Tests:** 707 collected: 677 run, plus 30 Postgres-only tests that are skipped without `TEST_DATABASE_URL`. The suite includes the per-revision migration round trip and worst-case `pii.mask` timing (under 200 ms each; measured about 25 ms).

### 2026-12-10 — PR #69: PDF extraction core (task 1.6a, PR 1 of 2, #10)

Task 1.6 stays open. Still to come: the review endpoints (1.6a, PR 2), then the vision LLM backend and the backend eval (1.6b). Issue #10 also lists **line items**; 1.6a leaves them out, so 1.6b has to add them or drop them from the issue.

**What shipped**
- **Storage:** PDF, PNG and JPEG attachments, at most 10 MB each and 10 per message, with the type decided by the file's bytes. The same bytes are stored once per org.
- **Ingest:** attachments are downloaded and checked before the transaction that stores them opens. A refused file never blocks its message.
- **OCR:** the `OcrBackend` protocol with a Tesseract backend and a fake one for tests.
- **Extraction:** vendor, document number, issue date, due date, total and currency, each with a confidence and source page. Any issue gives `needs_review`, blocking or not; only an extraction with no issue is `validated`.
- **Validation fixes:** `NaN` amounts crashed `validate()`, and `Infinity` amounts and `NaN` confidences passed it.
- **CLIs:** `extract`, and `make_documents` for the five synthetic PDFs and `gold.json`, which 1.6b and 1.10 reuse.
- **Migration 0005:** `documents`, `message_attachments`, `extractions`. Its downgrade drops stored files and reviews, unlike 0004, which refuses.

**Key design decisions** are in [ADR 0008](../decisions/0008-document-storage-and-ocr.md).

**Issues the reviewer found, and the fixes** (one pass of the read-only `reviewer` subagent; the fixes did not get a second pass)

| Finding | Severity | Fix |
|---|---|---|
| `1.240.00` (a misread comma) was read as 124000 with full confidence | High | Only well-formed amounts are trusted |
| A net or VAT amount was taken as the total when the real total had an unknown label | High | Capped when a larger amount or an unread total-like line exists |
| Values that continue after a separator (`1 ,240.00`, `2026.1107`) were cut short | High | The value must end its line |
| `From:` lines with a second column or a date gave a wrong vendor | High | Capped on digits, colons, document words and column gaps |
| A credit note or receipt quoting an invoice number was validated as an invoice | High | A title line is required; other kinds of document are `unknown` |
| A quote reference on an invoice was used as its number | Medium | Capped when the label does not fit the document type |
| A discount's "valid until" date was used as an invoice due date | Medium | Capped on invoices |
| A broken image could raise an error that was retried forever | Medium | Any image decoding error is `corrupt` and goes to review. Other permanent errors: #68 |
| Real OCR tests are skipped in CI | Medium | Intended for 1.6a (no Tesseract in CI); decision in #68 |
| A test of a failure "in the middle of the batch" failed before any message was stored | Low | It now fails on the third message |
| Dotted dates, SQL parameters in errors, one unbounded poppler call | Low | #68 |

The reviewer's wrong-value inputs are now 26 test cases. All 26 passed as certain before the fix, and none do now.

**Live Postgres** (compose `db`, which was at 0004):

| Step | Result |
|---|---|
| `upgrade head`, `downgrade 0004`, `upgrade head` | OK; 15 messages and 15 drafts unchanged |
| Schema drift | none |
| Concurrency tests (scratch database) | 40/40, including 10 rounds of two fetches storing the same two files |
| Same test without `ON CONFLICT` | 0/10 pass |
| `downgrade 0003` with a `sending` draft | Refused by 0004; the whole downgrade rolled back and the 0005 tables stayed |
| `seed_demo --org docs-demo` | 15 messages, 2 documents, 2 refused attachments (seed names without a file) |
| `cli.extract --org docs-demo`, twice | `needs_review=2`, then nothing left to do |

**Real Tesseract on the five PDFs** (5.5.5, macOS):

| PDF | Fields | Issues |
|---|---|---|
| INV-2026-1107 | Number misread, title line missed | `document_number:low_confidence`, `doc_type:low_confidence` |
| INV-2026-0981 (scanned look) | All right | `document_number:low_confidence` |
| Q-2026-0114 | All right | none, `validated` |
| INV-2026-1152 (no total) | All right | `total:missing` |
| INV-2026-2087 (EUR) | All right | none, `validated` |

The Docker image was built before the parser fix; Tesseract 5.5.0 inside it read the quote correctly.

**Tests:** 877 collected: 837 run, plus 40 Postgres-only tests. In CI the real Tesseract tests are skipped as well.

### 2026-12-10 — PR #70: extraction review endpoints (task 1.6a, PR 2 of 2, #10)

This completes 1.6a. Task 1.6 stays open for 1.6b: the vision LLM backend, the backend eval, and the decision on line items.

**What shipped**
- **Endpoints:** `GET /extractions` (default `needs_review`, keyset paginated), `GET /extractions/{id}`, and POST `approve`, `correct` and `reject`. No migration.
- **Same rules as draft review:** an identity that fails closed, 404 across orgs, `expected_version` with 409, and repeats as no-ops.
- **Approve** accepts low confidence; a blocking issue answers 422 until it is corrected. **Correct** can also set the document type, and validates the whole document again.
- **Audit:** rows name the corrected fields, never a value. The reject reason is masked.
- **Shared paging:** the cursor code moved to `api/paging.py`. A cursor with an out-of-range date now answers 422 on both lists.

**Key design decisions** are in [ADR 0009](../decisions/0009-extraction-review.md).

**Reviewer findings** (one pass of the read-only `reviewer` subagent; nothing high or medium)

| Finding | Severity | Fix |
|---|---|---|
| A form that sends every field was refused if an unchanged OCR value held a non-printable character | Low | Unchanged values are compared before they are checked |
| A second correction that omits a changed document type is answered as a repeat, not a conflict | Low | #68 |

**Live Postgres** (scratch database): the 13 new race tests pass, and all 13 fail without the version and status check. The 40 older Postgres tests were not rerun.

**Tests:** 1046 collected: 993 run, plus 53 Postgres-only tests.

### 2026-12-10 — PR #72: vision LLM OCR and the OCR eval (task 1.6b, #10)

This completes task 1.6. Line items moved to #68.

**What shipped**
- **Vision backend** behind `OcrBackend`, for Ollama and OpenAI. The model copies the page as text; the parser of 1.6a reads the fields. It is opt-in: `extract --backend vision`.
- **Doubt:** any line the model is not certain of sends the document to review.
- **Audit:** one `llm.call` row per page, committed as soon as the call ends.
- **Eval:** `python -m app.cli.eval_ocr` writes [`evals/ocr.md`](../../evals/ocr.md) and exits with 1 if a wrong value skipped review.
- No migration.

**Key design decisions** are in [ADR 0010](../decisions/0010-vision-ocr-and-eval.md).

**Reviewer findings** (one pass of the read-only `reviewer` subagent; the fixes did not get a second pass)

| Finding | Severity | Fix |
|---|---|---|
| A line marked uncertain could still end in a `validated` document: a title, an unreadable label, a second currency | High | Any uncertain line sends the document to review |
| A column gap returned as spaces, or two lines in one entry, gave a wrong vendor with full confidence | Medium | Runs of spaces count as a gap; a line break is invalid output |
| An OpenAI connect timeout marked every document as unreadable | Medium | The run stops and the documents wait |
| A database error could print field values | Medium | `hide_parameters` on the engine |
| Model calls were audited only after the whole document | Medium | One commit per call |
| A NUL in a reply caused an endless, billed retry on Postgres | Medium | Control characters are invalid output |
| The eval showed failed documents as `needs_review` | Low | Shown as failed; exit code 1 if nothing was read |
| `evals/ocr.md` has no vision numbers yet | Low | Needs a run with Ollama; keeping old results is in #71 |

**Eval with real Tesseract:** 34/35 items right, 0 wrong values skipped review, 0/5 documents auto-validated. The PR #69 entry lists two documents as `validated`. That did not reproduce: `main` and this branch both miss the title line on four PDFs (Tesseract 5.5.5, poppler 26.12.0). See #71.

**Eval with `qwen3-vl:8b`** (Ollama 0.40.21): 35/35 items right, 0 wrong values skipped review, 3/5 documents auto-validated, about 30 s per document. The sample is 5 synthetic documents. OpenAI vision has only been tested with mocks.

**Tests:** 1123 collected: 1070 run, plus 53 Postgres-only tests, which were not run.

## How to verify locally

```bash
./scripts/check.sh                      # ruff check, ruff format --check, pytest (1070 + 53 Postgres-only after 1.6b)

docker compose up -d --build
docker compose exec api alembic upgrade head
cd api && export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox
python -m app.cli.seed_demo             # stored=15 duplicates=0, then triaged=15 drafted=15 needs_human=0 skipped=0 failed=0
python -m app.cli.seed_demo             # stored=0 duplicates=15, triaged=0 (one more audit_log row)
```

Gmail itself needs an OAuth client in test mode; see the README. Tests never call Google.

### 2026-12-11 — 1.6a follow-up, part 1: parser doubt rules, invalid Unicode, OCR in CI (#68)

- Dotted dates, lost digits, truncated lines and over-long pages now send values to review ([ADR 0012](../decisions/0012-parser-doubt-rules.md)).
- Text that is not valid Unicode gets a 422 instead of a 500; validation errors no longer repeat the input.
- `pdftoppm` runs with a time limit and leaves no files behind.
- CI installs Tesseract and poppler, so the real-OCR tests run there.
- The "give up after 3 errors" item moved to 1.11 (#15).

### 2026-12-11 — 1.6a follow-up, part 2: arithmetic cross-check (#68)

- Line items must give the subtotal, and subtotal plus tax the total; otherwise the total goes to review ([ADR 0012](../decisions/0012-parser-doubt-rules.md)).

### 2026-12-13 — 1.6a follow-up, part 3: reopen and document download (#68)

- `POST /extractions/{id}/reopen` puts a `validated` extraction back into the review queue ([ADR 0013](../decisions/0013-reopen-and-download.md)).
- `GET /extractions/{id}/document` returns the file as an attachment and audits the download.
- A second `correct` without `doc_type` no longer counts as a repeat of one that changed the type.

### 2026-12-13 — 1.7 RAG, part 0: Postgres in CI (#11)

- CI runs a `pgvector/pgvector:pg16` service and sets `TEST_DATABASE_URL`, so the Postgres-only tests run on every PR instead of being skipped. They are needed before 1.7 adds a migration and pgvector queries.

### 2026-12-13 — 1.7 RAG, part A: knowledge base storage and ingest (#11)

- Migration 0006: `kb_documents` and `kb_chunks`, org-scoped, with a composite foreign key and a full-text index ([ADR 0014](../decisions/0014-knowledge-base-storage.md)).
- `python -m app.cli.kb` ingests and deletes `.md` / `.txt` files. Text is masked before it is stored or embedded.
- Embeddings: Ollama `nomic-embed-text`, or an offline word-hashing baseline.
- The migration is tested up, down and up again on real Postgres in CI; `REQUIRE_POSTGRES` makes those tests fail instead of skip.
- Retrieval and the triage flow are unchanged until part B.

### 2026-12-13 — 1.7 RAG, part B: hybrid retrieval in the triage flow (#11)

- Drafts now cite the org's own knowledge base: pgvector plus full-text search, merged by reciprocal rank fusion ([ADR 0014](../decisions/0014-knowledge-base-storage.md)).
- The fixed passages are gone from the app; `seed_demo` ingests five synthetic files instead.
- Every query filters by org and embedding model. Two-org and two-model tests run on real Postgres in CI.
- The retrieval eval (part C) is still open.

### 2026-12-14 — 1.10 evaluation, part 1: data (#14)

Added the eval knowledge base, the classification and retrieval cases with a separate tuning set, their format checks, and [ADR 0016](../decisions/0016-eval-design.md). Nothing has been run on them yet.

### 2026-12-14 — 1.10 evaluation, part 2: documents (#14)

Ten more synthetic invoices and quotes in `evals/documents`, four of them degraded scans, written by `make_eval_documents`. With the five fixtures they are the 15 document cases.

### 2026-12-14 — 1.10 evaluation, part 3: harness and classification (#14)

`python -m app.cli.eval` saves each finished case, resumes, keeps a 24-hour token budget, audits every model call and renders `evals/report.md` from the saved results only. The first suite is email classification, using the flow's own LLM step.

### 2026-12-14 — 1.10 evaluation, part 4: retrieval and citation (#14)

Full-text, vector and hybrid search are compared with the product's own functions on real Postgres. The minimum similarity is chosen on the dev cases. The citation suite runs the whole flow with hybrid retrieval.

### 2026-12-14 — 1.10 evaluation, part 5: documents (#14)

The 15 documents are read by Tesseract and, if configured, a local vision model, with the OCR eval's scoring. A vision model's finished documents are skipped on a later run.

### 2026-12-14 — 1.10 evaluation, part 6: results without a hosted model (#14)

First real run of the keyword baseline, hashing retrieval, Tesseract and `qwen3-vl:8b`, in [evals/report.md](../../evals/report.md). Still to run: `gpt-oss-20b` and `nomic-embed-text`. Neither retrieval method leaves an unanswerable email without passages.

### 2026-12-14 — 1.10 evaluation, part 7: `nomic-embed-text` retrieval (#14)

Vector alone found 15/17 gold passages in the top 3, hybrid 13/17, full-text 12/17: merging in full-text loses paraphrased questions. The similarity sweep on the dev cases is flat from 0.00 to 0.55, so the current 0.50 is as good as any value there. No mode left an unanswerable email without passages.

### 2026-12-14 — 1.10 evaluation, part 8: request limit (#14)

Groq allows 10 requests a minute. The eval now spaces its calls 7 seconds apart and waits out one refusal; the demo still never retries, and its token limit already keeps it to 3 emails a minute ([ADR 0015](../decisions/0015-public-demo.md)). `gpt-oss-20b` classified 22 of 25; citation is 6 of 20 run.

### 2026-12-14 — 1.10 evaluation, part 9: requests a day (#14)

Groq allows this account 100 requests a day. The demo now takes 25 emails a day and guards 75 requests; the eval stops at 60 requests a run and says what is left. Citation: 16 of 20 run.

### 2026-12-17 — 1.10 evaluation, part 10: citation finished (#14)

The last 4 citation cases ran (12 model requests). Citation is now 20/20 for both backends: `openai/gpt-oss-20b` cites a gold passage in 13/17, the keyword baseline in 11/17; on the 3 no-answer emails the model still cited once, the baseline 3 times. Gates in `evals/gates.json` pass, floors unchanged. Comparing several embedding models stays in v2.

### 2026-12-17 — 1.11 retries, part 1: the triage flow (#15)

Up to 3 calls per step on a timeout, a connection failure or invalid JSON, with a 1 s then 2 s wait; then `needs_human` with no draft, a `triage.fallback` audit row and one `llm.call` row per attempt. Rate limits and other errors are not retried. Nothing in the flow sends mail, so a retry cannot send twice. The eval runs with 1 attempt. Before/after table in [ADR 0019](../decisions/0019-retries-and-human-fallback.md). Part 2 (extraction) follows in its own PR; `SPEC.md` is ticked then.

### 2026-12-17 — 1.11 retries, part 2: extraction `repeated_failure` (#15)

A document that raises an unexpected error 3 times (counted from its `extraction.failed` audit rows, no migration) becomes a `needs_review` extraction with the blocking issue `repeated_failure` and an `extraction.repeated_failure` state-change row; it is not retried again. A missing OCR program does not count. The CLI prints `given_up=N`. Before/after table in the amendment of [ADR 0008](../decisions/0008-documents-ocr-and-review.md). `SPEC.md` 1.11 ticked.

### 2026-12-17 — 1.8 contact memory, part 1: store and recall (#12)

Migration 0008 (`contact_memories`, optimistic `version`, downgrade refuses while rows exist), pure rules in `domain/memory.py`, service `services/memory.py`, `PgContactMemory` for the flow. No address anywhere: memories hang on `contact_key`, a pseudonymous hash. Consent: SPEC.md covers sending only, so non-manual memories need a consenting contact and manual ones are always allowed ([ADR 0020](../decisions/0020-contact-memory.md)). The demo purge covers the new table. API and `remember` follow in parts 2 and 3.

### 2026-12-17 — 1.8 contact memory, part 2: API (#12)

`GET/POST /memories`, `PATCH /memories/{id}`, `DELETE /memories/{id}?expected_version=N` in `api/memories.py`, with the reviewer identity and org scoping of the drafts API. Contacts are named by `contact_key`; a new memory (always `manual`) names a message of the org, never an address. A stale version is 409 and changes nothing; another org's memory or message is 404. Tests cover identity, isolation, versions, validation and that no address or text reaches audit rows, logs or error bodies. The routes are not mounted in the demo (tested). No migration.

### 2026-12-17 — 1.8 contact memory, part 3: `remember` on edit (#12)

`POST /drafts/{id}/edit` takes an optional `remember` note. Nothing is remembered unless it is given and nothing is derived from the edit. The note is checked before the edit changes anything (empty, over 500 characters, or no consenting contact refuses the whole request with 422), then written as a `review_edit` memory with the draft as `source_ref`, in the same transaction as the edit and its audit rows. A stale version, another org's draft and a repeated edit remember nothing. Approving and remembering never send. `SPEC.md` 1.8 ticked.

### 2026-12-17 — 1.7 follow-up (#79), part 1: year ranges and dated file names

`mask()` keeps year ranges (`2025-2026`) and still masks numbers next to them; `check_source` accepts `notes_2026_12_13.md`. Amendment in [ADR 0014](../decisions/0014-knowledge-base-storage.md). Left in #79: the late failure after a changed embedding model, and stopwords counting toward the 100 search terms.

### 2026-12-17 — 1.7 follow-up (#79), part 2: stopwords and an early knowledge-base check

Stopwords no longer count toward the 100 search terms. A knowledge base embedded with another model now stops triage before the claim and the first LLM call, with the reason printed by the CLI ([ADR 0014](../decisions/0014-knowledge-base-storage.md) amendment). #79 is complete.

### 2026-12-17 — 1.6b follow-up (#71), part 1

- A quote without "valid until" raises `due_date:not_found` (non-blocking), so it is reviewed ([ADR 0008](../decisions/0008-document-storage-and-ocr.md) amendment).
- Failed model calls record the HTTP status and the first 200 masked characters of the provider's message (`ocr/errors.py`); any other error stays type-only.
- `eval_ocr` keeps the last measured results of a backend that was skipped, marked with their date, instead of writing "Skipped".
- Measured, not changed: Tesseract drops the large title line because `--psm 6` (one uniform block) skips it; `--psm 4` or `3` reads it. On the five PDFs `--psm 4` auto-validates 2/5 instead of 0/5 with 0 wrong values skipping review, but field accuracy falls from 34/35 to 33/35 (one document number). It widens what is validated without a human, so it waits for a decision. Left in #71 as well: `think: false` for qwen3-vl (needs a local Ollama run) and the cross-check of the two backends (a design change).

### 2026-12-21 — 1.6b follow-up (#71), part 2

- Tesseract now reads with `--psm 4`, configurable with `TESSERACT_PSM` (3, 4, 6, 11); decision and caveats in [ADR 0021](../decisions/0021-tesseract-psm-4.md). The sample is only 5 documents.
- `evals/ocr.md` re-run: auto-validated 2/5 (was 0/5), field accuracy 33/35 (was 34/35), 0 wrong values skipped review; both wrong document numbers are flagged. The vision results are kept from the earlier run.
- Left for the v2 issue (#117): `think: false` for qwen3-vl, and a cross-check of the two backends.

### 2026-12-21 — 1.9 tasks and Slack, part 1: tasks table and API (#13)

Migration 0009 (`tasks`: org-scoped, CHECK constraints, unique `(org_id, dedupe_key)`, optimistic `version`; the downgrade refuses while rows exist, up and down are tested). Pure rules in `domain/tasks.py`, service `services/tasks.py`, `GET/POST/PATCH /tasks` (stale version is 409, another org's task is 404, no delete). Titles are stored masked and never audited. The demo purge covers the table. The Slack notifier follows in part 2 ([ADR 0022](../decisions/0022-tasks-and-slack-notifications.md)).

### 2026-12-21 — 1.9 tasks and Slack, part 2: notifications (#13)

`SlackNotifier` posts `New <kind> task <id> (urgency: <level>) <link>`; the notice has no field for an email subject, title, sender or body. `SLACK_WEBHOOK_URL` (secret, environment only, `hooks.slack.com` only) and `APP_BASE_URL` are new settings. Urgent messages get one task and one notice after the outcome is committed; `POST /tasks` notifies too; every notice is audited (`notify.sent` / `notify.failed`) and a Slack failure never blocks intake. At most once: a timeout keeps the claim. A test caught httpx logging the webhook URL at INFO; a log filter drops those records. Tests use a stubbed transport, no network. Not built, for v2: LLM extraction of to-dos from messages, scheduled retries ([ADR 0022](../decisions/0022-tasks-and-slack-notifications.md)).

### 2026-12-21 — 1.5 follow-up (#66), part A: send deadline

`SEND_DEADLINE_S` (default 120, below the 300 s minimum lease) bounds how long `send_draft` waits for `provider.send`. Expiry is `send_unknown` with an audit row `send.deadline_exceeded`; it does not cancel the call, which runs on a daemon thread and may still succeed. No automatic resend; a late success is confirmed by reconcile through the Message-ID; `not_sent`, a new send and reconcile of a stale claim are refused while this process knows the call is still running ([ADR 0023](../decisions/0023-send-hardening.md)). 8 new tests. Still open in #66: thread fallback (part B), demo backfill (part C), consent re-check (moved to 2.9, #24), real-send check of the Message-ID (manual runbook).

### 2026-12-21 — 1.5 follow-up (#66), part B: thread fallback

If `find_sent` (Message-ID) misses, the send layer looks at the messages we sent in the draft's thread since the claim (`list_sent_in_thread`) and accepts one only if its normalized body hash, recipient set and subject all match. A manual reply by a person in the same thread (same recipient and subject, another body) is `ambiguous`, never `sent`; two matches are `ambiguous`; no match is `miss`. Audit `send.reconcile_fallback` carries counts only. No send path was added ([ADR 0023](../decisions/0023-send-hardening.md)). 16 new tests, including the manual-reply case.

**Runbook, real-send check (open, needs a live mailbox):** with the Gmail provider and one synthetic test thread, send one approved draft, open the message in Gmail (Show original) and compare its `Message-ID` with `drafts.outbound_message_id`. If they differ, `find_sent` is blind and the fallback is what protects reconcile; note it here and in ADR 0023. Tick the first box of #66 only after this.

### 2026-12-21 — 1.5 follow-up (#66), real-send setup helper

`python -m app.cli.real_send_setup --self-email ADDRESS` (dev only, refuses unless `APP_ENV=development`) prepares the runbook check above. It fetches only the one message matching `from:me to:me subject:"Message-ID check" newer_than:1d` (ids are listed first; 0 or more than 1 matches, or a sender other than `--self-email`, refuses before anything is downloaded, stored or sent to the LLM), upserts an email-consent contact for that one address (audited by contact id, never the address), triages that one message, and prints `draft_id` and `expected_version` only. It never approves or sends. 6 new tests.

### 2026-12-21 — 1.5 follow-up (#66), part C: demo backfill

`python -m app.cli.backfill_rfc_ids [--org ORG_ID]` fills `messages.rfc_message_id` for demo messages stored before migration 0004, from the synthetic fixtures, matched on provider and `provider_id`. It only fills a NULL, never overwrites, is org-scoped and idempotent; no migration, no deletion, no re-seed. Audit `backfill.rfc_message_id` holds counts only. 4 new tests. `.env.example` is edited by hand by Cindy: the keys are `APP_ENV`, `MAIL_PROVIDER`, `SEND_LEASE_SECONDS`, `SEND_DEADLINE_S`, all blank.

### 2026-12-21 — 1.5 follow-up (#66), real-send check result

Run on one live Gmail account, own address to own address, synthetic text, one approved draft (approve, then send: `sent`, one attempt).

- **Gmail rewrote the Message-ID.** We sent `<draft-<draft id>@ai-inbox.invalid>`; Gmail's Sent copy carries `<CAOysSD…@mail.gmail.com>`. `In-Reply-To` and `References` were kept and the reply is in the same thread. So `find_sent` (`rfc822msgid:`) is blind on Gmail, and the thread fallback of ADR 0023 is what protects reconcile after an unknown send.
- Reconcile on the sent draft answered 409 `nothing to reconcile: draft is sent`; the draft stayed `sent`. The fallback was **not** exercised against Gmail: that needs a `send_unknown` draft, which a normal send does not produce. It is covered by the stubbed tests of #122 only.

**#66 outcome:** deadline (#121), thread fallback (#122), backfill and `.env.example` done. The consent re-check just before the provider call is decided for task 2.9 (#24). The real-send check of the Message-ID was run on 2026-12-21 (see above).

### 2026-12-22 — 1.6b follow-up (#117), part A: `think: false` for the vision call

`LLMRequest` has an optional `think` flag. The Ollama provider sends it as top-level `"think"` in `/api/chat` (not in `options`) only when it is set; the vision backend sets `think=False`, since copying a page needs no reasoning pass. OpenAI ignores it, and no other call sets it.

Measured with `eval_ocr`, qwen3-vl:8b, the same 5 synthetic PDFs, same machine, one run each:

| | Before | After |
|---|---|---|
| Mean latency per document | 25.69 s | 11.13 s (-57%) |
| Field accuracy | 28/35 | 35/35 |
| Auto-validated | 3/5 | 4/5 |
| Wrong value that skipped review | 0 | 0 |

One run each: the accuracy difference may be partly run-to-run noise (the 2026-12-10 run read 35/35 with the thinking pass on), so only the latency change is claimed. Part B widens the sample. 2 new tests.

### 2026-12-22 — 1.6b follow-up (#117), part B: wider OCR eval sample

15 more synthetic documents (`make_documents.EXTRA_SPECS`, written to `api/app/fixtures/ocr_eval/` so the demo and the other evals keep the original five): other labels (Vendor, Seller, Estimate), US, UK, Swiss and German dates and amounts, a missing due date, currency and total, a long document number, and scans from clean to poor. `eval_ocr` now reads all 20. 1 new test (gold matches the specs; a perfect reader never skips review).

| 20 documents, 140 items | Tesseract (psm 4) | qwen3-vl:8b, `think: false` |
|---|---|---|
| Field accuracy | 134/140 (95.7%) | 91/140 (65.0%) |
| Auto-validated | 11/20 | 8/20 |
| Wrong value that skipped review | 0 | 0 |
| Documents with no result | 0 | 7 (timeout) |
| Mean latency | 0.24 s | 33.6 s |

- The five-document 100% for the vision model did not hold. All 7 misses are `document:timeout` at 60 s, and the 13 documents it did read scored 91/91. Run alone with a 240 s limit, X07 used all 8,000 output tokens in 209 s and returned invalid JSON: the model repeats itself until the cap. I did not check the other six one by one. It is safe (each goes to review) but it is not a latency problem `think: false` can fix. Not changed here.
- Tesseract's 6 wrong items are 2 document numbers on the original scans, 2 vendors (X04, X13, both flagged) and a total and currency on the smallest scan (X15, flagged). None skipped review.
- Auto-validation rates are still from synthetic data with one run per backend: they say what the rules do, not what real mail will do.

### 2026-12-22 — 1.6b follow-up (#117), part C: cross-check of two backends

Opt-in, off by default: `extract --cross-check`, or `cross_check_with=` in `extract_document` and `extract_new` ([ADR 0024](../decisions/0024-ocr-backend-cross-check.md)). A field validates only if Tesseract and the vision model read the same value; a difference is the blocking issue `<field>:backends_disagree`, a second backend that cannot read (timeout, invalid JSON) is `document:cross_check_unreadable`. No migration, no change to default extraction, no values in the audit row. `eval_ocr` gets a cross-check section from the same readings.

Measured with no model call, computed from the saved 20-document run: 7/20 auto-validated (Tesseract alone 11/20), 0 wrong values skipped review, 3 disagreements, 7 vision timeouts sent to review. The disagreements were already flagged by Tesseract, so on this sample the cross-check adds no safety, only 4 more reviews. Small synthetic sample, not an accuracy claim. 15 new tests. The vision looping problem stays in #130.

### 2026-12-22 — 1.5 follow-up (#127): verify the thread fallback live

Body normalization now strips both ends, so a draft with edge whitespace matches Gmail's stripped Sent copy ([ADR 0023](../decisions/0023-send-hardening.md), which also records why Gmail's own ids do not replace the fallback). 3 new test cases. Both live runs passed on 2026-12-22: A was reconciled `sent` / `found` through the thread with exactly one reply; B (Wi-Fi off, then a manual reply) stayed `send_unknown`, `ambiguous`, on two reconciles. Details in ADR 0023.

#### Runbook: force `send_unknown` on a self-send

Run A: the message leaves, expect `found`. Run B: nothing leaves and you reply by hand, expect `ambiguous`. Own address to own address, synthetic text only. Terminal 1 is the API; terminal 2 is everything else. Paste each block on its own.

**0. Before starting.** Time is between 16:00 and 05:00 Taipei (the test contact is in UTC; 21:00–08:00 UTC is quiet hours). In Gmail, `from:me to:me subject:"Message-ID check" newer_than:1d` shows nothing. Then send one new email from your address to itself: subject `Message-ID check`, synthetic text.

**1. Database** (terminal 2). Your `inbox` database is not touched.

```
cd /Users/linyouxuan/ai-inbox-assistant
docker compose up -d db
docker compose stop api
docker compose exec db createdb -U inbox inbox_127
```

**2. Exports** (both terminals)

```
cd /Users/linyouxuan/ai-inbox-assistant/api
source .venv/bin/activate
export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox_127
export APP_ENV=development
export DEFAULT_ORG_ID=demo
export MAIL_PROVIDER=gmail
export SUPABASE_URL=https://<project-ref>.supabase.co
export LLM_PROVIDER=openai
export OPENAI_BASE_URL=https://api.groq.com/openai/v1
export OPENAI_MODEL=openai/gpt-oss-20b
export LLM_REASONING_EFFORT=low
export LLM_MAX_OUTPUT_TOKENS=1024
unset EMBEDDING_PROVIDER SEND_DEADLINE_S
```

At the prompt, paste the Groq key and press Enter:

```
read -rs OPENAI_API_KEY
```

```
export OPENAI_API_KEY
```

**3. Migrate, ingest, check Gmail** (terminal 2). Expect two scopes and `gmail.send granted`.

```
alembic upgrade head
python -m app.cli.kb ingest app/fixtures/kb/*.md
python -m app.cli.gmail_auth --check
```

Only if the token is missing or expired:

```
read -rs GOOGLE_CLIENT_ID
```

```
read -rs GOOGLE_CLIENT_SECRET
```

```
export GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET
python -m app.cli.gmail_auth
```

#### Run A: expect `found` (Wi-Fi on)

**A1. API** (terminal 1; no `--reload`, stopping uvicorn kills a send still running)

```
SEND_DEADLINE_S=0.05 uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**A2. Set up** (terminal 2). Type your address at the prompt:

```
read -r SELF
```

```
python -m app.cli.real_send_setup --self-email "$SELF"
```

Expect `draft_id=… expected_version=1`. Put that id in the first line:

```
DRAFT=PASTE_DRAFT_ID
H=(-H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json')   # a token: deploy.md section 7
URL=http://127.0.0.1:8000/drafts/$DRAFT
SAFE='{outcome,reason,detail,status:.draft.status,version:.draft.version,attempts:.draft.send_attempts,has_provider_id:(.draft.provider_message_id!=null)}'
```

**A3. View** (do not share this output). Expect `pending`, version 1, synthetic body.

```
curl -s "${H[@]}" $URL | jq '{status,version,guardrail_flags,body}'
```

**A4. Approve.** Expect 200, `changed: true`, `approved`, version 2.

```
curl -s -w '%{stderr}HTTP %{http_code}\n' "${H[@]}" -d '{"expected_version":1,"acknowledged_flags":[]}' $URL/approve | jq '{changed,detail,status:.draft.status,version:.draft.version}'
```

On 422 `acknowledgement_required`, read the flags and reasons, and if you accept them, run this. It fills the flags in from the draft:

```
FLAGS=$(curl -s "${H[@]}" $URL | jq -c '.guardrail_flags')
curl -s -w '%{stderr}HTTP %{http_code}\n' "${H[@]}" -d "{\"expected_version\":1,\"acknowledged_flags\":$FLAGS}" $URL/approve | jq '{changed,detail,status:.draft.status,version:.draft.version}'
```

**A5. Send, once.** Expect **502**, `send_unknown`, reason `DeadlineExceeded`, version 4, attempts 1.

```
curl -s -w '%{stderr}HTTP %{http_code}\n' "${H[@]}" -d '{"expected_version":2}' $URL/send | jq "$SAFE"
```

| Other result | What to do |
|---|---|
| 200 `sent` (the send beat the deadline) | Do not send again. Delete the thread and repeat from step 0 with a new database (`inbox_127b` in steps 1–2) and `SEND_DEADLINE_S=0.01`. |
| 202 `deferred` | Nothing left. `quiet_hours`: send later in the window. `frequency_limit`: wrong database; stop. |
| 409 or 502 `send_failed` | Stop. |

**A6. Reconcile** (after about 30 s, API still running). Expect 200, outcome `sent`, reason `found`, version 5, `has_provider_id: true`.

```
curl -s -w '%{stderr}HTTP %{http_code}\n' -X POST "${H[@]}" $URL/reconcile | jq "$SAFE"
```

If it says `not_found`, run A7 **before** anything else. `send.reconcile_fallback` = `ambiguous`: **stop**, this is a real finding; change nothing to make it pass. `miss`: wait a minute and reconcile once more; if still `miss`, stop. Do not send or resolve.

**A7. Evidence**

```
AUDIT="select to_char(created_at at time zone 'UTC','HH24:MI:SS') t, action, payload->>'result' result, payload->>'candidates' candidates, payload->>'similar' similar, payload->>'found_by' found_by, payload->>'attempt' attempt from audit_log where entity='draft:$DRAFT' and action like 'send.%' order by created_at"
docker compose exec db psql -U inbox -d inbox_127 -c "$AUDIT"
```

Expect `send.claim` (once), `send.unknown`, `send.deadline_exceeded`, `send.reconcile_fallback` = `found`, `send.reconciled` = `reconcile+thread`. In Gmail the thread holds the test email and **exactly one** reply.

**Stop here and check the A5–A7 output and the reply count. Then delete run A's whole thread in Gmail** (run B needs exactly one matching message).

#### Run B: expect `ambiguous`

**B1.** Terminal 1: Ctrl-C, then restart with the default deadline:

```
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**B2.** Send a new `Message-ID check` email to yourself. Repeat A2, A3 and A4 (Wi-Fi **on**) with the new draft id. Same database: this is the second of the 2 allowed sends.

**B3.** Refresh the token, then turn **Wi-Fi off** (also unplug Ethernet or any hotspot):

```
python -m app.cli.gmail_auth --check
```

**B4.** Send once:

```
curl -s -w '%{stderr}HTTP %{http_code}\n' "${H[@]}" -d '{"expected_version":2}' $URL/send | jq "$SAFE"
```

Expect 502, `send_unknown`, a network error as reason. If HTTP 500 and the draft is still `approved`, the token refresh failed before the claim: reconnect and redo B3. If 200 `sent`, the network was still up: stop.

**B5.** With Wi-Fi **still off**: Ctrl-C in terminal 1, then run the B1 command again, so no leftover call can send later.

**B6.** Turn Wi-Fi on. Check that Sent has **no** reply to the new test email. Then reply by hand: To only your own address, subject unchanged (`Re: Message-ID check`), different synthetic text.

**B7.** Reconcile with the A6 command, then run both lines of A7 again (the `AUDIT=` line needs the new id). Expect 200, `send_unknown` / `not_found`, version 4; `send.reconcile_fallback` = `ambiguous`, `similar` 1; no `send.reconciled`.

**Never resend this draft or resolve it as `not_sent`.** It stays `send_unknown`.

#### Cleanup (after the results are checked)

1. Terminal 1: Ctrl-C to stop the API.
2. Drop only the test database (and `inbox_127b` if you made it). Do not drop `inbox`.

```
cd /Users/linyouxuan/ai-inbox-assistant
docker compose exec db dropdb -U inbox inbox_127
```

3. In Gmail, delete the test threads.

### 2027-01-02 — Faster CI

A pull request is checked in about 2.5 minutes instead of 8 to 9, with the same tests ([ADR 0045](../decisions/0045-faster-ci.md)). Postgres tests copy a database that was migrated once; the API tests run in four jobs and the browser tests in two; `api` is the last job and still the required check. README says how to run the API tests quickly on a laptop. New tests: `test_pg_copies.py`, `test_split_tests.py`. No application code and no migration.
