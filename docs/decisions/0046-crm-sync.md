# ADR 0046: The CRM hears of approved replies, through an outbox, without their text

Date: 2027-01-02 · Status: accepted (task 2.13, #28)

- **Builds on:** [ADR 0029](0029-background-worker.md) (the worker), [ADR 0036](0036-csv-contact-import.md) (where names come from), [ADR 0042](0042-extraction-webhook.md) (the same outbox)
- **Limits:** [ADR 0039](0039-automation-controls.md) (a pause and an opt-out do not stop this)

## Context

Sales and support people work in a CRM. They should see there that a customer wrote and that a reply was approved, without copying it by hand. The CRM is another company's system: it is sometimes down, and it should get no more than it needs.

## Decisions

### A small interface

`CRMProvider` (`app/domain/crm.py`) has three calls: create or update a contact, log an interaction, create a task. `app/crm/hubspot.py` is the only file that knows HubSpot's names; `app/crm/fake.py` is for tests and local use. Another CRM, such as Salesforce, would be one more file.

### When

- **When a reviewer approves a draft, as it is or edited.** Never before, and never for a rejected one.
- **A row in `crm_syncs` is written in the approval's transaction,** at most one per draft. The approval calls nobody, so it works while the CRM is down.
- The row holds ids, states, counts and times, no customer data. What is sent is read right before the attempt.
- Nothing is queued while no CRM is set up, so older approvals are never synced.

### What is sent

- **The contact:** email address and name.
- **One interaction:** time of the approval, channel, category, urgency, "Reply approved" and, if `APP_BASE_URL` is set, a link to the draft. It says approved, not sent: the send is a separate step and may never happen.
- **The tasks of that message that are open at the time of the sync:** masked title and urgency. Later ones are not sent.
- **Never** the message, its subject, the reply, document values or the contact memory.

### The contact

- **Matched by email address.** Created if missing. If it exists, only an empty name is filled; nothing is overwritten. HubSpot's first and last name count as one field, so that a half-filled name is not completed wrongly.
- **Our name comes from the contact import only.** Messages keep a bare address. The last word becomes HubSpot's last name.
- **Marketing consent and subscriptions are never touched.** Neither is the owner of the contact, nor any reminder.
- **Web forms are synced,** and the interaction says "address not verified": anyone can type any address into a form, but a reviewer has approved a reply to it.
- **Addresses that are no person are skipped:** no-reply, mailer-daemon, postmaster and bounce addresses, and anything that is no address. An `info@` or `support@` is synced, because people read it.

### One org, from the environment

`CRM_PROVIDER`, `CRM_TOKEN` and `CRM_ORG_ID`: all or none, or the process does not start. No page or route can set them, and the token is never shown. The fake is refused in production.

### HubSpot

Checked in HubSpot's documentation on 2027-01-02:

- **Sign-in:** a [service key](https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys), its way for a single account, as a bearer token. Scopes: `crm.objects.contacts.read` and `crm.objects.contacts.write`, which also cover notes and tasks.
- **API version `2026-09`,** over httpx, no new package.
- **The address is only ever in a request body,** never in a URL.
- **10 seconds for each call,** name lookup included. No redirects. The body of an error is not read; of a success only ids and the two name fields are used.
- **429 pauses all syncs** for the time in `Retry-After`, at most a day, or 10 seconds without one. The free plan allows 100 requests in 10 seconds; the worker makes one at a time.

### Delivery, and what can be doubled

- **`worker --sync-crm`,** off by default, one draft per step. It claims a row, commits, reads, and calls with no transaction open. A claim left by a crash is taken over after 2 minutes.
- **Each finished step is stored with HubSpot's id,** and is not done again.
- **Any failure is tried again** after 1 min, 5 min, 30 min, 2 h, 6 h and 15 h. The 7th failure makes it `failed`.
- HubSpot has no idempotency key. **Each note and task holds our reference, and a step whose outcome is unknown looks for it first.** A contact cannot be doubled: its address is unique there.
- **A note or a task can still be doubled** if HubSpot's search does not show it yet when we look, or if a call that timed out here arrives after we looked. HubSpot says its search may lag by a few moments; the first retry waits a minute.

### Who sees and does what

- Every member sees the state, attempts and last time on the draft page. **Only an owner may try a failed sync again,** with the version the page showed. Finished notes and tasks stay finished; the contact is matched again, because it may have been merged or deleted.
- **Audit:** `crm.attempt` for each attempt, `crm.failed`, `crm.skipped` and `crm.requeued`, with codes, counts and our own ids. The approval's own row says `crm_queued`.

### Not stopped by a pause or an opt-out

Both are about messages to a contact. This goes to the customer's own system, so neither stops it, and the pause dialog says so. **The sync must never cause a message to the contact:** it sends none and sets nothing that would. The architecture test fails if the CRM code can reach the send layer, a mailbox or an approval.

### Schema

Migration `0022`, with row level security, and no DELETE for `inbox_app`. The code before it runs on the new schema and syncs nothing.

## Limits

- **Workflows that the customer has set up in HubSpot** can react to a new contact, and could write to it. We cannot see or prevent that; [deploy.md](../deploy.md#sync-approved-replies-to-hubspot) says to check them first.
- If someone fills in the name between our read and our write, a moment apart, ours wins.
- **A slow CRM holds the worker up,** which has one thread: no new step begins after 20 seconds, so a turn can take up to about a minute. A dead one costs 10 seconds per attempt.
- Every API process needs the settings. One without them queues nothing, and those approvals are not synced later.
- 401 and 403 are retried like any other failure, and nobody is warned but on the page and in the audit log.
- The pause after a 429 is forgotten when the worker restarts.
- The downgrade drops the table: what still waits is lost, and so are HubSpot's ids.
- **Not yet tried with a real HubSpot account.** The tests use a local stand-in. Above all, that its search finds our reference is from the documentation, not seen.
- Calls are not synced: there is no voice agent yet.
- Not in the public demo.
