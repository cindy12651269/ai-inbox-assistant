# ADR 0045: Emails to our own members go through Resend, on a path that cannot reach a contact

Date: 2027-01-02 · Status: accepted (task 2.15, #30)

- **Builds on:** [ADR 0042](0042-extraction-webhook.md) (the outbox), [ADR 0029](0029-background-worker.md) (the worker), [ADR 0027](0027-billing.md) (Stripe's signed webhook), [ADR 0033](0033-microsoft-sign-in.md) (the sign-in callback)
- **Limits:** [ADR 0039](0039-automation-controls.md) (a pause does not stop this)

## Context

Members should be able to sign in by an emailed link, hear about invoices of their plan, and get a daily summary. Until now the program sent email only to contacts, as approved replies. A second way to send email must not become a way around that approval.

## Decisions

### Three emails, two senders

| Email | Who makes and sends it | Audited by us |
|---|---|---|
| Sign-in link | Supabase, with Resend as its SMTP server | **No** |
| Invoice notice | Our worker, through Resend's HTTP API | Yes |
| Daily digest | Our worker, through Resend's HTTP API | Yes |

**Our API never sees the sign-in email, so it cannot audit it.** Supabase's own auth log is the record. This is the one place where the issue's "each email type is audited" does not hold. The template is in [`docs/email/magic-link.html`](../email/magic-link.html) and is pasted into Supabase by hand.

### The sign-in link

- **For an existing account only** (`shouldCreateUser: false`), with the publishable key. No `service_role` key anywhere. Password sign-in stays. Off unless `EMAIL_LINK_SIGN_IN=true`.
- **The answer is the same for a known and an unknown address.** Supabase's own answer differs, and so does the time it takes. So the page answers as soon as the request is on its way, with one fixed sentence and the same cookies, and ignores what comes back. The price: a person is not told that sending failed. The server logs the status, never the address.
- **It uses the callback that was there,** with PKCE: a code is worth something only with the verifier cookie of the browser that asked. So a link opened in another browser does not sign in, and nobody can be signed in to someone else's account by a link sent to them. `next` waits in a cookie and passes the same rule as before.
- A second request for the same address within a minute is not sent on: it would replace the verifier that the first link needs.

### Who gets a notice

- **Only a signed-in member of the org, never a contact, and only after turning it on themselves.** All are off by default. Nobody sees or changes another member's setting.
- **The address is the `email` claim of the member's own verified access token,** read when they turn a notice on. No request field holds an address, and `user_metadata`, which a user can write, is ignored. It is kept in `notice_settings` only while a notice is on.
- **Someone who leaves the org gets nothing more.** The setting goes with the membership (a foreign key with `ON DELETE CASCADE`), and membership, role and setting are read again right before every attempt.
- **Invoice notices are for owners.** We read "invoice notice" as the invoice of our own Stripe plan.

### Invoice notice

`invoice.paid` and `invoice.payment_failed` come through the existing signed webhook and its protection against repeated events. The notice is queued in the transaction that stores the event. The unique key is the invoice for a paid one, and the invoice with the attempt number for a failed one. It names no amount. After 3 days unsent it is dropped.

### Daily digest

- Once per member and UTC day, queued only within the hour `DIGEST_HOUR_UTC`. Nothing to report ends it as `cancelled`, without an email.
- It has four counts: drafts waiting, extractions to review, open tasks and failed sends. `services/digest.py` is the only file of this path that touches those tables, and it can only count.

### Content

Templates in code, as text and simple HTML, with every value escaped. No customer name, subject, message text, document value or task title. Each email says why it came and links to `/notices`, where it is turned off. No remote images, no tracking of ours; Resend's tracking is a setting of the domain and stays off.

### The outbox

- **A row is written in the transaction of its cause, and a unique key prevents doubles.** It holds no address and no text: both are made right before sending.
- **`worker --send-notices`,** off by default, at most one notice per step, after triage, replies and the webhook. Claim, commit, check again, call with no transaction open. A claim left by a crash is tried again after 2 minutes.
- **5 attempts:** again after 1 min, 10 min, 1 h and 4 h (or Resend's `Retry-After`, up to an hour, if that is longer), then `failed`. One bad notice waits for its own next attempt while the others go on.

### Resend

Read in its documentation on 2027-01-02.

- **`Idempotency-Key: notice/<row id>`, the same on each attempt.** Resend keeps it for 24 hours; all attempts fit in about 5. So a repeat after a timeout or a crash does not send twice.
- **If the counts changed in between,** Resend answers 409, because the key is known with another text. Whether the first one arrived is then not known to us, so the notice ends as `unknown` and is not tried again.
- **Free plan: 100 emails per UTC day for the whole account.** We stop at 80, by Resend's own count (`x-resend-daily-quota`) and by ours, and leave 20 for sign-in links. At the limit, notices wait for the next UTC day. It allows 10 requests a second; we leave 0.2 s between two.
- `httpx`, no new package. 10 seconds for the whole attempt, no redirects. The body is never stored or logged; on a 409 or 429 at most 4 KB are read to find an error name from a fixed list.
- **Without an own domain** only `onboarding@resend.dev` can send, and only to the address of the Resend account itself.

### Settings

`RESEND_API_KEY`, `NOTICE_FROM` and `DIGEST_HOUR_UTC`: all or none, and with them `APP_BASE_URL`, or the process does not start. Without them nothing is queued and the page says that email is not set up; turning a notice off still works.

### How this fits "never send without human approval"

That rule is about messages to **contacts**, written by a model, in the name of the organization. These notices are written by us, hold counts and fixed sentences, and go only to the person who turned them on. That act is the approval, and it can be taken back on the page that every email links to.

**The two paths cannot be mixed up,** and `api/tests/test_architecture.py` proves it: the notice path cannot name messages, contacts or documents, uses no mail adapter and nothing of the send layer but its time limit, and has one call with an address, which comes from the member's own setting. Only the worker command may use its client and sender, and the reply path uses none of it.

**The pause of ADR 0039 stops replies to contacts, not these notices.** An org that pauses wants to hear about failed payments and waiting drafts all the more. The pause dialog says so. To stop all notices, run the worker without the flag.

### Audit

`notice.setting` for each change a member makes, `notice.queued`, `notice.attempt` for each attempt (number, outcome, status or a code from a fixed list), `notice.cancelled` with its reason, and `billing.invoice`. Codes and ids only, no address.

### Schema

Migration `0021`, with row level security and grants as on the other tables, without DELETE. The code before it runs on the new schema. The downgrade drops both tables: all settings, and what waits.

## Limits

- **The address is as verified as Supabase's "Confirm email" setting makes it.** With that off, someone could sign up with another person's address and turn on a digest to it. It must be on before sign-ups open.
- **If a member changes their sign-in address,** notices go to the old one until they turn one off and on again. The page shows both addresses.
- **A worker that does not run during the digest hour sends no digest that day.**
- Anyone can ask for sign-in links to an address that has an account. Supabase sends one per minute and address and limits the total; enough of them use up the day's emails. A captcha in Supabase is the remedy before sign-ups open.
- A mail scanner that opens links can use one up. The person then asks again or uses the password.
- Resend accepting an email does not mean that it arrived. Bounces and complaints are not read.
- Our own count of 80 is per org. Resend's count covers all orgs, but we learn it only from its answers.
- One worker per org, as before. The public demo has no route, page or link for any of this, and the worker refuses the flag there.
- Not tried with a real Resend account.
