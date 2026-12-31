# ADR 0035: Consent is checked twice, and nothing goes out past the send layer

Date: 2026-12-31 · Status: accepted (task 2.9, #24)

- **Amends:** [ADR 0007](0007-review-api-and-send-layer.md) (the consent check, the rules and the architecture test)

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

### Rules at the edges

- **An unknown, empty or malformed time zone blocks** (`invalid_timezone`). Taking UTC instead could send at night. `upsert_contact` refuses such a zone. `tzdata` is a declared dependency, so a machine without zone files does not block every contact.
- **A send leaves the frequency window exactly `window` after it was made.** Before, the retry time was still refused.
- **With more sends in the window than the limit,** the retry time is when enough of them have left, not when the oldest has.
- **A frequency retry that falls in quiet hours** moves to their end.
- **Daylight saving:** quiet hours end at the contact's local time on both sides of a clock change.
- **A deferral is written only if the draft is still as it was read** (version and status).
- The rules take any channel. Only email has a provider.

### What the architecture test refuses

`api/tests/test_architecture.py` reads the syntax tree of `app/` and `scripts/`:

- Any mention of `.send`, not only a call, and `"send"` as a string. The whole program has one, in `send/service.py`. Inside an adapter it is allowed only in the functions that make up `send()`.
- A network library, or `subprocess`, in a file that is not on that library's list. A third-party package on no list, so that a new SDK is always a decision.
- The adapters outside a list of files, their private members outside themselves, dynamic imports, and `getattr` with a name built at run time.

One snippet per known bypass proves that it is caught. Static checks do not stop someone who hides a call on purpose; review does.

**What leaves the program and is not a message to a contact:** Slack notices to our own team, Stripe, model and embedding calls, sign-in keys and OAuth tokens, the web app and the gateway calling our API, and Supabase's account emails to our users.
