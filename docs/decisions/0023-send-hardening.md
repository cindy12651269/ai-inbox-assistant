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
