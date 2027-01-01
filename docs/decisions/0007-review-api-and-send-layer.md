# 0007 — Review API and send layer: approval bound to content, one claim, one Message-ID, consent at send time

- **Status:** Accepted
- **Date:** 2026-12-09, task 1.5 (#9)
- **Amended by:** [ADR 0035](0035-consent-and-send-rules.md) (a second consent check, queued sends, the rules' edge cases, the architecture test), [ADR 0039](0039-automation-controls.md) (pauses, and the lock on them)
- **Amends:** [ADR 0001](0001-mail-provider-interface.md) (`MailProvider` gains `find_sent` and threading fields), [ADR 0006](0006-triage-hardening.md) (bounded `pii.mask` input)

## Context

Before this task, drafts stopped at `pending`. The domain allowed `approved|edited → sent` in one step, and the only review endpoint was an in-memory stub. Task 1.5 adds review and sending. This PR guarantees three invariants:

- **(A)** Nothing is ever sent without explicit human approval.
- **(B)** A draft is never sent more than once, including after crashes and retries.
- **(C)** Missing or revoked consent blocks a send. Quiet hours and frequency limits defer it; they never fail it.

Mail providers give no transaction across "send" and "write the result". A crash between the two, or an ambiguous error such as a timeout, leaves us unsure whether a message left. A naive retry would then send it twice.

## Decision

### State machine (pure, `domain/drafts.py`)

```
pending ─approve─▶ approved ─┐
pending ─edit────▶ edited ───┼─claim_send─▶ sending ─confirm_sent─▶ sent
pending ─reject──▶ rejected  │                │ ─fail_send────▶ send_failed
              send_failed ───┘                └─mark_unknown──▶ send_unknown
send_unknown ─confirm_sent─▶ sent        send_unknown ─resolve_not_sent─▶ send_failed
send_failed  ─confirm_sent─▶ sent        (the message was found after all)
```

- **Reviewer-only actions.** Only an actor `reviewer:<id>` may approve, edit, reject, `claim_send` or `resolve_not_sent`. A `system:*` actor can never start a send. That keeps (A) in pure code.
- **`send_failed` vs `send_unknown`.**
  - `send_failed` means the provider *definitely* refused: `SendRejected`, raised for HTTP 4xx other than 408. Only that state may be retried, and only by a reviewer's explicit `claim_send`.
  - Everything ambiguous ends in `send_unknown`: 408, 5xx, timeouts, connection errors, and a stale claim that reconcile could not find. `send_unknown` can never be claimed directly.
- **Approval binds to content.** Approve and edit store `approved_body_hash = sha256(body)`. `claim_send` refuses when the hash no longer matches. The send layer checks it three times:
  - in the domain
  - in the claim's `WHERE approved_body_hash = :h`
  - after the claim, on the row it is about to send
- Every allowed and forbidden (state, action) pair is unit-tested.

### Review API (`app/api/drafts.py`)

- **Endpoints:**
  - `GET /drafts` lists drafts, filtered by status, with keyset pagination on `(created_at, id)`, org-scoped.
  - `GET /drafts/{id}` returns the draft, its message, flags with reasons, cited passages (id, source, text snapshot) and acks.
  - `approve`, `edit` (edit-and-approve), `reject` (with a reason), `send`, `reconcile`, `resolve-send`.
- **Guardrail acknowledgement.**
  - Approval needs `acknowledged_flags ⊇ flags`.
  - An edit re-runs `check_draft` on the new text. A 422 lists every flag on it, `new_flags` among them, and nothing changes.
  - Who acknowledged which flag against which body hash is stored in `drafts.flag_acks` and in a `draft.flags_acknowledged` audit row.
- **Optimistic locking.** Every write is `UPDATE … WHERE id, org_id, version = :expected, status = :from` and bumps `version`.
  - Of two reviewers, the database lets one through. The other gets 409, unless it asked for exactly what already happened (a repeated approve, or the same edit): that is a 200 no-op with no audit row.
- **Identity.** Every endpoint needs one, because the org comes from it. Since task 2.2 it is a Supabase sign-in ([ADR 0025](0025-tenant-isolation.md)).
  - Reviewer and org ids must be free of PII, because they are stored unmasked in audit refs.
- **Org isolation.** Every query filters `org_id`. Another org's draft is 404, never 403, so existence does not leak.

### Send layer (`app/send/service.py`): the only caller of `provider.send`

1. **Checks.**
   - Status in `approved | edited | send_failed`, `version` matches, body hash matches.
   - **Pre-send lookup:** if the draft was ever claimed, `find_sent(Message-ID)` runs first. Found means `sent`, with no new send.
   - **Consent:** `consent.decide(contact, EMAIL, now, recent_sends)`.
     - The contact is looked up by the original message's sender. **The recipient is never an API input**: `SendIn` forbids extra fields.
     - Blocked (no contact, no email consent, opted out): `send.blocked`, status unchanged, 409.
     - Deferred (quiet hours, frequency): `send_not_before` is set, `send.deferred` is written, status unchanged, 202. No auto-send: the reviewer sends again later.
   - **Per-recipient lock.** The recipient's contact row is read `FOR UPDATE` and held until the claim commits. Two sends of *different* drafts to one recipient are therefore serialised: the second counts the first's `sending` draft in its frequency check, and sees any consent change committed meanwhile. Postgres test: with one send allowed per window, concurrent sends give exactly one `sent` and one `deferred`. Without the lock, the same test fails every time.
2. **Claim.** A conditional `UPDATE … SET status='sending', outbound_message_id, send_claimed_at, send_attempts+1, version+1 WHERE …version, status, approved_body_hash` runs, with a `send.claim` audit row. It is **committed before the provider is called**.
   - Two concurrent sends: one claims, the other gets 409. This is tested on SQLite and on Postgres: there, both callers pass every check and then race to the UPDATE.
3. **Provider call:** a reply in the original thread (`threadId`, `In-Reply-To`/`References` from the stored `Message-ID`). No database transaction or row lock is held during the call.
4. **Outcome.** A conditional `UPDATE … WHERE status='sending' AND send_attempts = :mine` sets one of:
   - `sent` with the provider id
   - `send_failed` with a masked, truncated error
   - `send_unknown`

   `send.success`, `send.failed` or `send.unknown` is audited.

   **A late success is never lost.** If the call outlived the lease and reconcile already moved the draft to `send_unknown`, a success the provider then reports still confirms it as `sent` (`send.success` with `late: true`). That success is the only proof the message left; dropping it would invite a resend.
   - `SEND_LEASE_SECONDS` must be at least 300.
   - Gmail HTTP calls time out after 60 s, so the lease outlasts any call five times over.
   - The provider message id goes in the masked audit payload, not typed refs. An all-digit id looks like an ID number to the refs PII guard, and must never fail the write after a real send.
   - `send_error` is masked and bounded before it is stored on the draft or returned by the API.

### One Message-ID per draft (the idempotency key)

- Every attempt of a draft carries the same header `Message-ID: <draft-{draft_id}@ai-inbox.invalid>`, stored in `drafts.outbound_message_id` (unique).
  - The domain is reserved (RFC 2606).
  - The id is stable, so any attempt that did leave can be found by any later check.
- **Reconcile** (endpoint and `python -m app.cli.reconcile_sends`) never sends. It acts on `send_unknown`, and on `sending` claims older than `SEND_LEASE_SECONDS` (default 600, a crashed or hung process):
  - found by `find_sent`: `sent`
  - otherwise: `send_unknown`, for a human
- **`resolve-send`.**
  - `outcome=sent`: a human saw it go → `sent`.
  - `outcome=not_sent`: allowed only when the last claim is older than the lease **and** `find_sent` still misses; then → `send_failed`.
  - If `find_sent` finds the message during a resolve, the draft becomes `sent`, whatever the human said.
- **A stuck draft is never resent blindly.** `sending` can only be moved on by reconcile after the lease. `send_unknown` only by a human. A retry from `send_failed` repeats the `find_sent` check right before the claim.

### Remaining risk (documented, accepted)

- **Search lag.** "Not found" is safe only if the mailbox search indexes a sent message within the lease. The Hypothesis test draws a lag below the lease.
  - If a provider's index ever lags longer, a human who resolves `not_sent` after the lease can still cause a duplicate.
  - The same holds for a human who resolves `not_sent` while knowing better.
  - Mitigations: the lease is configurable, the pre-send `find_sent` runs again on every retry, and every resolve is audited with the reviewer.
- **Gmail may rewrite a custom `Message-ID`.** Gmail is known to set its own Message-ID on some sends, and `rfc822msgid:` search would then miss. **This must be verified on a real send** before Gmail sending is relied on.
  - The failure mode is safe: a miss leaves the draft for a human, never resends.
  - Fallback, not implemented yet (follow-up): search the thread (`threadId`) for messages from us sent after `send_claimed_at`.
- **Consent after the claim.** A revocation committed after the claim commits (milliseconds before the provider call) is not seen. The consent check and the claim themselves are serialised per recipient (below).

### Consent source: a `contacts` table

- No consent data existed, so this PR adds `contacts(org_id, email, timezone, consents[], opted_out)`, unique per org and address.
- **No contact means no consent: blocked.**
- `seed_demo` creates one contact per demo sender: email consent for all but one without consent and one opted out.
- Contact changes are audited by contact id, never by address.
- Imports (2.8) and full per-channel rules (2.9) build on this table.

### Bounded masking (`pii.mask` callers)

`pii.mask` was super-linear on adversarial input: its email and phone patterns rescanned word/dot and digit/separator runs from every start. Since #83 a match starts only at the start of a run, and the log cut walks back with a loop; the bounds below stay as a second guard. It takes about 18 ms at 5,000 characters and grows quadratically from there. Every caller now has a bounded input:

| Caller | Input | Bound |
|---|---|---|
| `audit.record` payload strings | free text (errors, reasons, prompts) | **new:** `truncate_for_log` to 2,000 chars, then mask |
| `audit.record` actor | reviewer / system id | **new:** 200 chars, then mask |
| `ids.is_safe_ref` | audit refs | **new:** refused over 255 chars before masking |
| `guardrail.check_draft` | draft body | `DraftReply` ≤ 5,000 and edit API ≤ 5,000; **new:** `ValueError` above 5,000 |
| `guardrail._echoable` | 24-char window widened to ≤ 256 per side | already bounded |
| `ids.is_valid_ref_id` | slug ≤ 64 or UUID (checked before masking) | already bounded |
| `ingest._rejected_ref` | provider id cut to 64 | already bounded |

- **The cut never leaves a fragment too short to be masked.** `truncate_for_log` drops the partial token at the cut and any trailing run of digits and separators. "call 415 555 0134" cut after "415 555" does not leave six visible digits.
- **Timing test** (`tests/test_pii_bounds.py`): worst-case inputs of 100,000 characters through `mask_for_log`, `audit.record` and `is_safe_ref`, and the same inputs at the 5,000-character guardrail cap. Each must finish within 200 ms. Measured: about 25 ms.

### Migration 0004

- **Adds:**
  - review and send columns on `drafts`: version, hashes, acks, send state
  - a CHECK constraint on `drafts.status`
  - `messages.rfc_message_id`
  - `contacts`
- **Backfill:** `original_body = body` and `retrieved_passage_ids` = the cited ids, the only ones 0002 kept.
- **Downgrade refuses** with `DowngradeRefused` (a RuntimeError) if any draft is `sending`, `send_failed` or `send_unknown`. It changes nothing in that case.
  - Remapping `sending` or `send_unknown` to `approved` would let the old code resend a message that may have left.
  - Remapping `send_failed` would hide a failure.
  - Settle those drafts first.

### Gmail scope

`SCOPES` already requested `gmail.send`, but a token may have been granted read-only.

- `python -m app.cli.gmail_auth --check` refreshes the token and prints only the granted scope names.
- `GmailProvider.from_token(require_send=True)`, used by the send layer when `MAIL_PROVIDER=gmail`, fails closed without `gmail.send`.
- Consent now uses `prompt=consent`, so re-running `gmail_auth` re-issues the token with every scope.
- `MAIL_PROVIDER` defaults to `fake`: the demo data uses `example.*` addresses.

## Consequences

- **What the invariants rest on:**
  - (A) holds as long as `app/send/` is the only caller of provider `send`. `tests/test_architecture.py` enforces that for every package, including `getattr(p, "send")`.
  - (B) and (C) are checked after every step of a Hypothesis `RuleBasedStateMachine`, over random approve / edit / reject / send / retry / reconcile / resolve / consent / clock / failure / crash / tamper sequences.
  - Injected bugs fail the machine: no consent check, resolve at any time, blind `find_sent`, unknown treated as failed.
- **Frequency counting** counts `sent`, `sending` and `send_unknown` drafts to the same address: when in doubt, a message counts as sent.
- **No auto-send.** `auto_send_allowed` is stored but nothing reads it. An auto-send rule needs its own ADR, and must go through `send_draft` with a system actor, which the domain currently refuses.
- **Retention.** The reviewer sees the full message and draft. Audit rows carry ids, hashes and reason codes, never bodies or addresses.
