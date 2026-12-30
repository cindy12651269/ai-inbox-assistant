# ADR 0032: A reply leaves only through the mailbox that received the message

Date: 2026-12-30 · Status: accepted (plan approved by Cindy), built (task 2.7, #22)

## Context

There is one configured provider per process, and until now `send_draft` never compared it with where a message came from. With Outlook and IMAP next to Gmail, and with accounts that can be changed in the settings, a reply could leave through another mailbox, and a search of another mailbox could "prove" that a message never left.

## Decisions

- **`messages.provider` holds the mailbox identity**, not the provider's name: `fake`, or `<kind>:<16 hex of the SHA-256 of the account>` (`domain/mailbox.py`). Gmail takes the address from `users.getProfile`. The account is hashed because it is usually an email address. No migration: the column has room, and the unique key `(org_id, provider, provider_id)` keeps working.
- **One ingest path** (`services/ingest.store_messages`) stores every message and writes the `mail.fetch` audit row. A provider that cannot give an identity stores nothing.
- **The guard is in the send layer and fails closed.** `send_draft`, `reconcile` and `resolve_send` refuse (409, `send.refused`) before consent, any claim and any call about the draft: `unverified_sender` (the message is not mail), `mailbox_unknown` (the provider cannot name its mailbox) or `wrong_mailbox` (anything but an exact match, an unknown or empty stored value included). `_find_ours` checks again. The draft is not changed.
- **A refused reconcile or resolve leaves the draft as it is.** To settle it, configure the receiving mailbox again.
- **The commands use `make_provider`.** `fetch` and `worker --fetch` follow `MAIL_PROVIDER`, and refuse `fake`, whose mail is made up.

## IMAP and SMTP (part 2)

- **Standard library only** (`imaplib`, `smtplib`, `email`). Certificates and host names are always verified, with no setting to turn that off.
- **`provider_id` is `UIDVALIDITY.UID`.** A server that resets UIDVALIDITY changes every id, so for IMAP a message that has a Message-ID is also known by sender, Message-ID, subject and body. Without a Message-ID it is stored.
- **Only new ids are downloaded.** The fetch lists the UIDs, asks which are stored, ends that transaction, and downloads the rest; a message whose storing failed is therefore offered again. A message skipped by the content rule has no row under its new id, so it is downloaded again on each fetch until it leaves the window.
- **`thread_id` is the thread's first Message-ID** (`References`, else `In-Reply-To`, else its own; hashed if over 255). A reply names that root and its parent.
- **A refusal is certain only if the server said so before or about the message:** anything up to and including an unanswered `DATA`, or an explicit 4xx/5xx after the body, is `send_failed`. A lost connection, a timeout or an unreadable reply at or after `DATA` is `send_unknown`.
- **The Sent copy is ours to save**, after the server accepted the message, unless the server saved it itself. A failure to save it never turns a sent message into an error.
- **So `not_sent` is refused for IMAP.** Not finding a message in Sent proves nothing: a connection lost after `DATA` leaves no copy. A reviewer checks the mailbox or replies by hand, then marks the draft `sent`. Gmail keeps its own copy, so it is unchanged.
- **Limits:** a message over 25 MB is stored from its headers, and a body over 100,000 characters is cut; both say so in the body.

## Outlook (part 3)

- **Graph v1.0 over `httpx`**, personal accounts, delegated permissions `Mail.ReadWrite`, `Mail.Send`, `User.Read`, `offline_access`. Sign-in is the device code flow on `/consumers`, a public client with no secret.
- **Why `Mail.ReadWrite`** (it also allows changing and deleting mail): `sendMail` needs only `Mail.Send`, but it returns no id, and the docs do not say it keeps a Message-ID we set. A reply is therefore built as a draft (`createReply`, then `PATCH`) and sent, which gives the id before anything leaves.
- **The id is immutable.** With `Prefer: IdType="ImmutableId"` an item's id does not change when it moves between folders of one mailbox, so the draft's id is the sent message's id ([Microsoft Learn](https://learn.microsoft.com/en-us/graph/outlook-immutable-id)). The Sent copy may appear a little later, and moving an item to an archive mailbox changes its id.
- **`find_sent` uses an extended property** that holds our Message-ID. The thread fallback (ADR 0023) filters Sent Items by time and matches `conversationId` itself.
- **Recipients are set, not inherited:** the draft gets the stored sender as its only recipient, with cc and bcc cleared.
- **Failures:** anything before `/send` is `send_failed`, and so is a 4xx of `/send` but 408; in both the unsent draft gets one try at deletion. Anything else is `send_unknown`, and the draft is never deleted then. `/send` is never retried; reads retry a 429 up to 3 times.
- **Nothing secret is logged:** no token, device code or Graph error body. Errors carry a status or Microsoft's short error code.
- **Not tried against Microsoft.** #34 registers the app and must check: the sign-in, the property lookup, the immutable id after a send, and that the reply stays in its thread.

## Web forms (part 4)

- **`POST /intake/form`**, not mounted in the public demo. The API checks the gateway's HMAC itself (300 s either way), with shared test vectors in `testdata/`. The payload is `id`, `email`, `subject` (optional), `message`, and no other key.
- **The org is `FORM_ORG_ID`**, never anything in the request, and it needs its `orgs` row (503 without), so form messages are always metered.
- **Order, in the transaction that inserts:** a per-org advisory lock, the same id, the same content, the limits. Committing releases the lock, so nothing may commit in between: `store_messages` takes these checks as `admit`.
- **Same id, same content:** `duplicate`, even at the limit. **Same id, other content:** 409 and nothing is stored, so a real message is never dropped as if it had been taken. **Same sender and text** (NFC, whitespace collapsed, case kept) within 10 minutes of server time: `duplicate`.
- **Limits:** 5 stored per sender and 60 per org in an hour, then 429 with `Retry-After`. A 409, 429 or 503 after a good signature writes a log line with a code only; it writes no audit row.
- **The address is unverified.** A form message (`source="form"`) is never sent to, creates no contact or consent, and has no contact memory either way: none is recalled for its draft, and the API refuses to remember anything from it. Otherwise a stranger who types a customer's address would get that customer's history into a draft.

## Limits

- **Signed by a server.** The secret signs each submission, so the form's own back end must do the signing; a secret in browser code would let anyone submit.
- **Rolling back past part 1** with form messages stored would make them sendable to the typed address. Do not.
- **Old `gmail` rows name no account.** They are sendable, and count as already stored, with whichever Gmail account is configured. Only one test account was ever connected. If another account were configured, a reply to an old message could leave through it.
- The identity follows the account's address. An account whose address changes is a new mailbox, and the drafts of the old one can no longer be sent.
- Going back to code older than this stores new Gmail mail under `gmail` again, so mail already stored under the new value would be stored a second time.
