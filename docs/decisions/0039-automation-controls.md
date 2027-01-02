# ADR 0039: A pause stops every reply at the send layer, and a revoked consent is remembered

Date: 2027-01-01 · Status: accepted (task 2.11, #26)

- **Amends:** [ADR 0007](0007-review-api-and-send-layer.md) (the checks and their locks), [ADR 0035](0035-consent-and-send-rules.md) (queued sends, the second check), [ADR 0036](0036-csv-contact-import.md) (the limit on revoked consent)
- **Does not cover:** the webhook for extractions ([ADR 0042](0042-extraction-webhook.md)), the CRM sync ([ADR 0046](0046-crm-sync.md)) and confirmed invoices ([ADR 0048](0048-quickbooks-invoices.md)), which go to the customer's own systems, and the emails that members turned on for themselves ([ADR 0047](0047-member-notices.md))

## Context

A reviewer could stop one reply by not approving it, but nobody could stop all of them, or all of them to one person. An opt-out could only come from a CSV file. And a contact's consents listed only what is granted, so an old file could grant again what someone had taken back.

## Decisions

### Two pauses

- **For the org: one row in `org_automation`,** with paused, who, when and a version. No row means never paused. **For a contact: columns on `contacts`,** so it needs a contact.
- **A pause comes before every other rule,** the org's first. The answer is `paused` (409): nothing is sent, nothing is queued, the draft stays approved, and `send.blocked` is written. It has no retry time, because nobody knows when it ends.
- **Only sending stops.** Triage and drafting go on, so drafts wait for review.
- **Queued sends wait and are not claimed.** Their 24-hour expiry still applies and is never extended: a reply that is two days late is not what the reviewer agreed to. After a resume they go through every check again. The worker writes no audit row for waiting; a press of Send while paused leaves an earlier request as it was.
- **If the pause cannot be read, nothing is sent.** Before the claim the draft stays approved. After it, the draft stays `sending` and is settled by reconcile, as after a crash.

### Nothing slips between the check and the claim

Locks are taken in this order, by everyone:

| Who | Locks |
|---|---|
| A send, until its claim commits | contact row, org pause (shared), draft |
| Pause or opt out a contact | contact row, then its queued drafts |
| Pause or resume the org | org pause (exclusive), nothing else |
| CSV import | its own lock, then contacts in address order |

- **The org pause is an advisory lock,** because there is no row to lock before the first pause. Sends share it, so they do not wait for each other.
- **A pause therefore commits before the first check, which sees it, or after the claim.** Then the second check, right before `provider.send`, sees it: `send_failed` with `paused: <code>` or `consent_revoked: <code>`, and nothing was sent.
- There is no cycle, so no deadlock. A pause waits only for the time from check to claim, never for a mail provider.
- **What is left:** a pause that commits after the second check, while the provider is being called, does not stop that one reply. The page says so.

### Who may do what

- Any member may pause the org, and pause, resume or opt out a contact. **Only an owner may resume the org:** stopping must be easy, starting again is the decision.
- **The org's pause and resume name the version the page showed.** A page that is out of date gets a 409 and the state as it is now. Asking for what is already so changes nothing and writes nothing.
- The app stores no names, so the page says "you" or "member" with the start of the user id that the audit log shows.

### Opt-out

- **For every channel, at once.** It ends the contact's queued sends, each with an audit row, in the same transaction.
- **A sender who is no contact becomes one,** opted out and without consent, so that a later import cannot add them with consent.
- **There is no undo in the app,** and the confirmation says so.

### Revoked is not "never asked"

- **`contacts.revoked` lists the channels a contact took back.** A "no" in an import adds to it.
- **A later "yes" in a file does not lift it.** The preview counts these rows and shows the channel, and the digest covers it, so a revocation between preview and import ends the import.
- **Consent dropped because the phone number changed is not a revocation:** the person took nothing back. A file may grant it again.
- Only `upsert_contact` lifts it, when it is called with that consent. Seeds and hand checks use it; no page or route does.

### Schema

Migration `0018`. Row level security and grants are as on the other tables, without DELETE on `org_automation`. **The code before it runs on the new schema but ignores a pause,** so restart every API process and worker. The downgrade refuses while an org or contact is paused or a channel is revoked, because it would start sending again without saying so.

## Limits

- **Existing contacts are not backfilled.** What was revoked before `0018` is not known, and the preview says so.
- Nothing in the app lifts a revocation or an opt-out. A contact who agrees again needs someone with database access.
- The sender of a web form message is whatever was typed there, so an opt-out may be for an address its owner never used here. That errs on the side of not writing.
- The public demo has none of these routes.
- The banner is read when a page is opened or changed, not while it stays open. The server checks on every send.
