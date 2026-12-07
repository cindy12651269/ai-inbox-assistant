# 0006 — Triage hardening: claim before triage, explicit provider, unknown usage, wider guardrail

- **Status:** Accepted
- **Date:** 2026-12-07, issue #60 (follow-ups from PR #53, task 1.4)
- **Amends:** [ADR 0005](0005-triage-flow.md)

## Context

The reviewer of PR #53 left seven low-severity findings, collected in #60:

- Two runs on the same message both call the LLM. The unique `drafts.message_id` stops a second draft, but both runs are billed.
- `OPENAI_MODEL` or `OLLAMA_MODEL` set without `LLM_PROVIDER` quietly uses the keyword baseline.
- An OpenAI reply without `usage` is stored as 0 tokens and $0.
- Several guardrail gaps: a draft written with no retrieved passage raises no flag; the wordings in #57 are missed; "$250" is shown as "$2"; and the spelled-out-number pattern is quadratic.

Nothing auto-sends yet. #57 still marks the guardrail gaps as "must be done before any auto-send rule exists".

## Decision

### Claim before triage

- `triage_message` first claims the message: one `UPDATE messages SET triage_status='processing', triage_claimed_at=:now WHERE id=:id AND triage_status='new'`, committed with a `triage.claim` audit row, before any LLM call. Of two concurrent runs, the database lets only one change the row.
  - On Postgres (READ COMMITTED), the second UPDATE waits for the first and then re-checks the WHERE clause, so it sees zero rows.
  - The run that loses commits a `triage.skipped` audit row (`already_claimed` or `already_triaged`) and returns `skipped` without calling the LLM.
- **Lease.** A crash (not an exception) would leave the message `processing` forever. The new column `messages.triage_claimed_at` (migration `0003`) records when it was claimed. A `processing` claim older than `CLAIM_LEASE` (10 min) may be taken over: `triage_new` selects these too, and the claim audit row records `stale_claim_taken_over`. Ten minutes is far above one run's worst case (three calls at the 60 s timeout).
- **Writes check the claim.** Storing the outcome (`drafted` / `needs_human`) and releasing on failure (`processing → new`) both use `WHERE triage_status='processing' AND triage_claimed_at=:mine`.
  - If a run was taken over, its write updates nothing. It raises `ClaimLostError`, goes through the normal failure path (its `llm.call` rows and `triage.failed` are kept) and leaves the new owner alone.
  - The unique draft key is still the last line of defence.
- **Status audit.** Every status change is audited: `triage.claim` (`new|processing → processing`), `draft.create` / `triage.needs_human` (`processing → …`), and `triage.failed` (`processing → new`, or no change if the claim was lost).

### Provider must be explicit when a model is configured

- If `LLM_PROVIDER` is unset and `OPENAI_MODEL` or `OLLAMA_MODEL` is set, `make_llm` raises `LLMConfigError`. The message names the settings, never their values. The CLIs print it as one `error:` line and exit 1.
- A key or base URL alone (`OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OLLAMA_BASE_URL`) does not trigger the error. It doesn't say which provider was meant, and a shared shell often exports a key for other tools.
- Empty and whitespace-only values count as unset for every setting. `.env.example` lists every key blank (`KEY=`), so `cp .env.example .env` gives the baseline with no error. A test parses the key names in that file to check this.
- CLI output says why the baseline runs: `LLM_PROVIDER=baseline` or `no LLM provider configured`.

### Unknown usage is null

- `LLMResponse.input_tokens` and `output_tokens` may be `None`. An OpenAI reply with no `usage` (or null counts) records tokens and cost as null, never 0.
- Ollama does the same for missing counts. Its cost stays 0 because the model runs locally.
- A real 0 is still recorded as 0.

### Guardrail: wider, still biased to over-flag

No existing rule was removed or narrowed. New rules:

- **`no_sources`:** a draft written with no retrieved passage.
- **`restricted_category`:** `quote` and `invoice` drafts never auto-send, whatever the text says. #57 asked for this so the guardrail does not rely on regexes alone.
- **Unicode.** Rules run on the NFKC form of the body (`¹⁵⁰` → `150`, `＄` → `$`). Any character with a Unicode numeric value (`½`, `Ⅻ`, `三`) raises `amount`, a check that is not a regex.
- **Spelled-out numbers without currency** ("three hundred", "twenty", "half") raise `amount`, unechoed. "one" and vague quantifiers are left out, so "one of our team" stays clean.
- **Commitments without a digit or promise phrase.**
  - A future tense followed (within two words) by an action verb: "will arrive", "will be returned", "shall deliver".
  - Time words: noon, midday, midnight, fortnight, end/close of business, EOD/COB, shortly, ASAP.
  - "in full".
  - "will get back to you" is deliberately not a commitment: it promises a reply, not an outcome.
- **Whole amounts in reasons.** Currency patterns capture the whole number ("$250", "$1,250.00"). A match is shown only if it has at most 12 digits and touches no further digits, directly or across one separator. Otherwise the reason says only that an amount is present. This keeps a card-like "4111 1111 1111 1111 dollars" or "$4,111,111,111,111,111" out of reasons and the audit trail.
- **Bounded repeats.** The spelled-out-number pattern repeats at most 8 times (it was `*`), and a worst-case timing test covers number-word runs and every new rule.

## Consequences

- Even fewer drafts will be eligible for auto-send: every quote and invoice, every draft without a source, and most drafts with a future-tense action. That is intended; a needless flag costs one review.
- A second LLM check for commitments (suggested in #57) is not built. It belongs with the auto-send rule, which does not exist yet.
- The SQLite race test uses `BEGIN IMMEDIATE`, so writers wait as they would on a Postgres row lock. With plain `BEGIN`, SQLite can fail a racing write with "database is locked" instead of waiting.
- `pii.mask` is quadratic on long digit/separator runs: about 25 ms at the 5000-character `DraftReply` cap, within the guardrail time budget. It predates this change and is not part of it.
- Retry-then-human stays in 1.11 (#15). A failed run still leaves the message `new` for the next run.
