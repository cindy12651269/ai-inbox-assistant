# ADR 0032: A reply leaves only through the mailbox that received the message

Date: 2026-12-30 · Status: accepted (plan approved by Cindy), part 1 built (task 2.7, #22)

## Context

There is one configured provider per process, and until now `send_draft` never compared it with where a message came from. With Outlook and IMAP next to Gmail, and with accounts that can be changed in the settings, a reply could leave through another mailbox, and a search of another mailbox could "prove" that a message never left.

## Decisions

- **`messages.provider` holds the mailbox identity**, not the provider's name: `fake`, or `<kind>:<16 hex of the SHA-256 of the account>` (`domain/mailbox.py`). Gmail takes the address from `users.getProfile`. The account is hashed because it is usually an email address. No migration: the column has room, and the unique key `(org_id, provider, provider_id)` keeps working.
- **One ingest path** (`services/ingest.store_messages`) stores every message and writes the `mail.fetch` audit row. A provider that cannot give an identity stores nothing.
- **The guard is in the send layer and fails closed.** `send_draft`, `reconcile` and `resolve_send` refuse (409, `send.refused`) before consent, any claim and any call about the draft: `unverified_sender` (the message is not mail), `mailbox_unknown` (the provider cannot name its mailbox) or `wrong_mailbox` (anything but an exact match, an unknown or empty stored value included). `_find_ours` checks again. The draft is not changed.
- **A refused reconcile or resolve leaves the draft as it is.** To settle it, configure the receiving mailbox again.
- **The commands use `make_provider`.** `fetch` and `worker --fetch` follow `MAIL_PROVIDER`, and refuse `fake`, whose mail is made up.

## Limits

- **Old `gmail` rows name no account.** They are sendable, and count as already stored, with whichever Gmail account is configured. Only one test account was ever connected. If another account were configured, a reply to an old message could leave through it.
- The identity follows the account's address. An account whose address changes is a new mailbox, and the drafts of the old one can no longer be sent.
- Going back to code older than this stores new Gmail mail under `gmail` again, so mail already stored under the new value would be stored a second time.
