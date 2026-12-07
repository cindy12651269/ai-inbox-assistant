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
- **Lease.** A crash (not an exception) would leave the message `processing` forever. The new column `messages.triage_claimed_at` (migration `0003`) records when it was claimed. A `processing` claim older than the lease may be taken over: `triage_new` selects these too, and the claim audit row records `stale_claim_taken_over`.
  - The lease is `FlowDeps.claim_lease`, set from `LLM_TIMEOUT_SECONDS` by `claim_lease_for`: twice the configured timeout for each of the three calls, plus a minute, and never under 10 minutes. 60 s gives 10 min, 300 s gives 31 min.
  - The timeout applies to each HTTP phase, not to the whole call, so this is a margin, not a guarantee. A takeover of a live run is still caught by `ClaimLostError`.
  - `LLM_TIMEOUT_SECONDS` must be finite and at most 3600.
  - A fixed lease would let a slow but live run (a local model with a raised timeout) be taken over, and then both runs would call the LLM.
- **Writes check the claim.** Storing the outcome (`drafted` / `needs_human`) and releasing on failure (`processing → new`) both use `WHERE triage_status='processing' AND triage_claimed_at=:mine`.
  - If a run was taken over, its write updates nothing. It raises `ClaimLostError`, goes through the normal failure path (its `llm.call` rows and `triage.failed` are kept) and leaves the new owner alone.
  - The unique draft key is still the last line of defence.
- **Status audit.** Every status change is audited: `triage.claim` (`new|processing → processing`), `draft.create` / `triage.needs_human` (`processing → …`), and `triage.failed` (`processing → new`, or no change if the claim was lost).
  - `triage.skipped` gives the status read just after the failed claim. The reason is `already_claimed` (`processing`), `already_triaged` (`drafted` / `needs_human`), or `lost_claim_race` (already back to `new`, because the winner failed and released it).
- **Failure cleanup never leaves the claim held.** If the full cleanup (release, buffered `llm.call` rows, `triage.failed`) cannot be written, for example because one buffered entry is refused, a minimal cleanup is committed: the release, every buffered entry that can be written (each in a savepoint, so billed `llm.call` rows survive), and a `triage.failed` marked `audit_incomplete` with `audit_entries_dropped`. Otherwise the message would sit in `processing` until the lease ran out, with no record of the failure.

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
- **Whole amounts in reasons.** Currency patterns capture the whole number ("$250", "$1,250.00"). A match (amount or promise phrase) is shown only if all three hold:
  - it has at most 7 digits, below the 8 from which `pii.mask` sees a phone number or ID;
  - it touches no further digits, directly or across one separator;
  - masking it, with 24 characters of context on each side widened to whole tokens, changes nothing.

  Otherwise the reason says only that an amount or promise is present. This keeps "tomorrow at 4155550134", "$4155550134", "4111 1111 1111 1111 dollars" and "$4,111,111,111,111,111" out of reasons. Reasons are stored unmasked on the draft, so this matters.
- **Bounded repeats.** The spelled-out-number pattern repeats at most 8 times (it was `*`), and a worst-case timing test covers number-word runs and every new rule.

- **`pii.mask` phone separators** now also accept Unicode dashes (U+2010–U+2015, U+2212), `/`, `·` and `•`, with up to three separators between digits. "415–555–0134" and "415 - 555 - 0134" were not masked anywhere, audit payloads included. This masks more, never less, and some slash dates with 8+ digits are now masked too, which is the safe direction.

## Consequences

- Even fewer drafts will be eligible for auto-send: every quote and invoice, every draft without a source, and most drafts with a future-tense action. That is intended; a needless flag costs one review.
- A second LLM check for commitments (suggested in #57) is not built. It belongs with the auto-send rule, which does not exist yet.
- Race tests use file-backed SQLite with `BEGIN IMMEDIATE`, so writers wait instead of failing with "database is locked".
  - That also serializes the whole `triage_message` call, so a second test loads the message as `new` in both sessions and races `_claim` itself. Only the conditional UPDATE can pick one winner there; a check-then-act claim would fail.
  - Postgres (READ COMMITTED) re-checks the WHERE clause after the row lock, which is what production relies on.
- `pii.mask` is quadratic on long digit/separator runs: about 25 ms at the 5000-character `DraftReply` cap, within the guardrail time budget. It predates this change and is not part of it.
- Retry-then-human stays in 1.11 (#15). A failed run still leaves the message `new` for the next run.
