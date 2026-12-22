# 0023 — Send layer hardening: an overall deadline, and a thread fallback for a rewritten Message-ID

- **Status:** Accepted (plan approved by Cindy before implementation)
- **Date:** 2026-12-21, follow-up #66 of task 1.5
- **Builds on:** [ADR 0007](0007-review-api-and-send-layer.md)

## Context

Two findings from the review of the send layer (#65) need a design decision, not just a fix: the provider timeout bounds one socket operation and not the whole call, and Gmail may rewrite our Message-ID, which would blind `find_sent`.

## Decision 1: an overall deadline around `provider.send`

`SEND_DEADLINE_S` (default 120, must be below 300, the minimum lease) bounds how long `send_draft` **waits** for the provider (`app/send/deadline.py`).

- **Expiry does not cancel the call.** The call runs on a daemon thread that Python cannot stop. The message may still leave.
- So expiry is `send_unknown` (audit `send.deadline_exceeded`, with `call_may_still_run`), never `send_failed`. The claim (`send_claimed_at`, `outbound_message_id`) stays as it is.
- **No automatic resend.** `send_unknown` can never be claimed directly (ADR 0007). Nothing retries.
- **A late success is found, not stored.** The thread never touches the database. Reconcile finds the message by Message-ID and confirms `sent`.
- **The lease is not released early.** `not_sent` needs the lease to have passed (unchanged), and is also refused while this process knows the call is still running (`call_in_flight`). A new send of the draft and reconcile of a stale `sending` claim are refused the same way.
- Not covered: a call still running in another process (or after a restart). There the lease (≥ 300 s, longer than the deadline) and the Message-ID lookup remain the protection, as in ADR 0007.
- The Gmail client is not thread-safe; a background call that outlives the deadline can overlap with the next request on the same client. Accepted: it needs a call that trickles for longer than the deadline, and the Gmail per-operation timeout (60 s) ends it.

The httplib2 timeout stays as it was: it applies to each socket operation, not to the whole request.

## Decision 2: a thread fallback when the Message-ID is rewritten

Gmail may replace our `Message-ID`, so the `rfc822msgid:` search (`find_sent`) would miss a message that left. When it misses for a draft that was claimed, the send layer lists the messages we sent in the draft's thread since the claim (`MailProvider.list_sent_in_thread`, read-only, Gmail `threads.get`) and applies one pure rule (`domain.sending.match_thread_candidates`).

- **Sender and time are never enough.** A person may have replied by hand in the same thread. A candidate is the draft's message only if all three match: the normalized body hash (the approval's `body_hash`, taken after normalizing line endings and stripping whitespace at both ends of the whole body; see below), the recipient set (exactly the one recipient), and the reply subject.
- **Exactly one full match is `sent`.** Two full matches are `ambiguous` (a duplicate is already there). A message with the right subject and recipient but another body is `ambiguous` too: it is not ours, and a human decides. No match is `miss`. Ambiguous and miss both leave the draft `send_unknown`, as before.
- The window starts 2 minutes before `send_claimed_at` (clock skew). The body hash, not the time, is what identifies the message.
- Used at all three places that look a message up: the pre-send check, reconcile and resolve. It never sends. Each use writes `send.reconcile_fallback` (draft id, `found`/`ambiguous`/`miss`, counts): no address, subject, body or Message-ID.
- Limit: only the last claim's time is stored, so a message from an earlier attempt that left late and was rewritten is not found by the fallback. A human still decides then.
- Still to verify on one real Gmail send whether Gmail rewrites the header at all (runbook in the stage doc). The fallback is the safety net until then.

## Verified on a real send (2026-12-21)

On one real Gmail send (own address to own address, synthetic text), Gmail replaced our custom `Message-ID` with its own `<…@mail.gmail.com>`; threading headers were kept. `find_sent` therefore misses on Gmail, and the thread fallback (Decision 2) is the path that confirms an unknown send. The fallback itself was seen live on 2026-12-22 (see below).

## Update (2026-12-22, #127)

### Body normalization

`parse_gmail_message` strips the whole plain-text body of the Sent copy, but the normalization removed only trailing newlines. A draft with a leading newline or a trailing space therefore never matched and came out `ambiguous`. `normalize_body` now normalizes line endings and then strips both ends. Text inside the body is still compared exactly. The approval's `body_hash` and the sent text are unchanged.

### Gmail's own message and thread ids instead of the Message-ID

**Decision: keep the thread fallback.** Gmail's message id cannot be the primary key for an unknown send: `send` returns it only on success, and then we already store it. A `send_unknown` draft has no message id to look up. The thread id is known before the send, and the fallback already uses it. Creating a Gmail draft first would give an id before sending, but needs a wider scope and a new send path (not verified).

### Thread fallback verified live (2026-12-22)

Two runs on real Gmail (self-send, synthetic text), runbook in the stage 1 doc.

- **Message left:** the send was `send_unknown` (`DeadlineExceeded`, 0.05 s); reconcile marked it `sent`, `found` (version 5; `send.reconcile_fallback` = `found`, 1 candidate, 0 similar; `found_by` = `reconcile+thread`). One `send.claim`, exactly one reply in the thread.
- **Nothing left, manual reply:** with Wi-Fi off the send was `send_unknown` (`ServerNotFoundError`). After a reply by hand, reconcile, run twice, kept it `send_unknown` / `not_found` (version 4; `ambiguous`, 1 candidate, 1 similar; no `send.reconciled`).

