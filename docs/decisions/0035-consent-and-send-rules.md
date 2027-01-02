# ADR 0035: Consent is checked twice, a held-back send is queued, and nothing goes out past the send layer

Date: 2026-12-31 · Status: accepted (task 2.9, #24)

- **Amends:** [ADR 0007](0007-review-api-and-send-layer.md) (the consent check, the rules, the deferral and the architecture test), [ADR 0029](0029-background-worker.md) (the worker may now send)
- **Amended by:** [ADR 0039](0039-automation-controls.md) (a pause holds queued sends back, and is checked both times)

## Context

The send layer already checked consent, opt-out, quiet hours and frequency under a lock on the contact, before the claim. Three things were open: a revocation committed after the claim was not seen (#66), some rules were wrong at the edges, and the architecture test missed simple ways around the send layer.

## Decisions

### A second consent check, after the claim

- **What:** once the claim is committed and the body hash is read again, consent and opt-out are read again, right before `provider.send`. A deleted contact counts as revoked.
- **Fresh:** the check reads columns in a transaction of its own. The session keeps loaded objects after a commit, so reading the entity again would return the old consent. That transaction ends before the provider call, so none is open during it.
- **Not frequency or quiet hours.** The draft's own claim would count against the limit.
- **If revoked:** the draft goes `sending → send_failed` with `send_error` `consent_revoked: <reason>`, a `send.blocked` audit row says `stage: after_claim`, and the API answers `blocked`. No new status: `send_failed` already means that the message definitely did not leave.
- **Sending again is safe.** It needs a reviewer, looks for the message with `find_sent`, and runs every check first.
- **What remains:** a revocation committed after this read. The window lasts until the provider accepts the message: usually well under a second, but seconds when a token is refreshed or for Outlook's three calls. Closing it would need a row lock held during the provider call (up to `SEND_DEADLINE_S`), which ADR 0007 rules out.
- **If the check itself fails** (the database is gone), the draft stays `sending`, as after a crash, and reconcile settles it.

### A send held back by quiet hours or the frequency limit is queued

ADR 0007 left the draft `approved` and asked the reviewer to press Send again. Now that press is kept and leaves later.

- **Only a reviewer's press of Send makes a request.** An approval does not, and neither does a `send_not_before` from before the queue. The request is six columns on `drafts` (migration `0016`, all set or none): its id, who asked and when, the approved body hash and draft version it is for, and when it expires. No personal data: the reviewer is an internal id.
- **Any change to the draft ends it.** Every transition clears the columns. Code from before `0016` does not, but it changes the version: selection and claim both compare status, version, hash and expiry, and the worker clears what is left over (`send.request_void`).
- **When due, it goes through `send_draft`** with every check again. The domain still lets only a reviewer claim, so the claim names the reviewer who asked; its audit row adds `dispatched_by: worker` and the request id. The other rows name `system:dispatch`, with `requested_by`.
- **What happens then:** sent; deferred again (it waits for the new time, or ends if that is past its expiry); blocked (it leaves the queue). A claim ends the request, so `send_failed`, `send_unknown` and a crash are never retried by the worker.
- **The reviewer must still be a member of the org,** or the request ends. There is no exception on a local machine: a sign-in is the only identity there too (ADR 0025).
- **Whoever commits first wins.** Every write of the dispatcher names the request id, the version and a sendable status. If a cancel, a new press or a claim came first, it writes nothing. Any member may cancel; the draft stays approved.
- **Send pressed again** runs every check now. Queued again: the new request replaces the old. Blocked: the old one ends too. No decision (the mailbox does not answer): the old one stays.
- **It expires 24 hours after it was first due,** never extended, so a worker that was off for weeks sends nothing stale. A request that is due and then deferred by days, because another reply took the last place, therefore goes back to the reviewer.
- **One bad draft does not stop the others.** Before each dispatch the worker looks for an id no message has; if the mailbox does not answer, the whole queue waits and nothing is claimed. A draft that fails on its own backs off alone.
- **`python -m app.cli.worker --send-queued`,** off by default, one org, one reply per tick, before triage, with its own pauses. It stops at the start without the send permission, and refuses `DEMO_MODE=true`. The demo has no send route, so it queues nothing either.

**Limits:**

- Nothing leaves while no worker with the flag runs. The page says whether one was seen in the last 3 minutes (below), and 15 minutes after the due time that the reply is late.
- An expired request is shown as expired at once, but its audit row is written when a worker next runs.
- A slow mail call holds up triage, by `SEND_DEADLINE_S` at most for the send itself.
- The mailbox is asked just before the claim. If it goes away in between, the send ends as `send_failed` or `send_unknown`, as when a reviewer presses the button.
- A reply to mail of another mailbox than the configured one waits, and expires.
- The backoff of a draft is in memory. A restart tries it at once.

### Is a send worker running? (#186)

- **The worker writes one row per org in `send_workers`,** at most once a minute, also while sending is paused or the mailbox is down. It rests no longer than until the next write. A write that fails stops no reply. There is no audit row: nothing about the product changed.
- **Seen in the last 3 minutes counts as running.** Otherwise the page says since when none was seen, or that none ever was. One message or mail call that takes longer than that makes a running worker look absent until it is done.
- **With `MAIL_PROVIDER=imap` the worker logs in to SMTP at its start** and sends nothing. A refused login or an unreachable server stops it, in words that name neither the account nor the server's reply. The architecture test lets that one function open the connection, and no more.
- **Audit rows of a send carry `reason_code`,** a code from a fixed list (`domain.send_reasons`), and the audit page shows it. The key `reason` also holds what reviewers type, so it stays hidden. Rows from before show no reason.

### Rules at the edges

- **An unknown, empty or malformed time zone blocks** (`invalid_timezone`). Taking UTC instead could send at night. `upsert_contact` refuses such a zone. `tzdata` is a declared dependency, so a machine without zone files does not block every contact.
- **A send leaves the frequency window exactly `window` after it was made.** Before, the retry time was still refused.
- **With more sends in the window than the limit,** the retry time is when enough of them have left, not when the oldest has.
- **A frequency retry that falls in quiet hours** moves to their end.
- **Daylight saving:** quiet hours end at the contact's local time on both sides of a clock change.
- **A held-back send is written only if the draft is still as it was read** (version and status).
- The rules take any channel. Only email has a provider.

### What the architecture test refuses

`api/tests/test_architecture.py` reads the syntax tree of `app/` and `scripts/`:

- Any mention of `.send`, not only a call, and `"send"` as a string. The whole program has one, in `send/service.py`. Inside an adapter it is allowed only in the functions that make up `send()`.
- A network library, or `subprocess`, in a file that is not on that library's list. A third-party package on no list, so that a new SDK is always a decision.
- The adapters outside a list of files, their private members outside themselves, dynamic imports, and `getattr` with a name built at run time.

One snippet per known bypass proves that it is caught. Static checks do not stop someone who hides a call on purpose; review does.

**What leaves the program and is not a message to a contact:** Slack notices to our own team, checked extractions to the customer's own webhook ([ADR 0042](0042-extraction-webhook.md)), notices to our own members who turned them on ([ADR 0047](0047-member-notices.md)), invoices that a person confirmed, to the org's accounting program ([ADR 0048](0048-quickbooks-invoices.md)), Stripe, model and embedding calls, sign-in keys and OAuth tokens, the web app and the gateway calling our API, and Supabase's account emails to our users.
