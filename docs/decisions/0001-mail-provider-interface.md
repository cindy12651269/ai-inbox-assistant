# 0001 — Mailbox access behind a `MailProvider` interface

- **Status:** Accepted
- **Date:** 2026-12-02 (protocol in c13b896), implemented in PR #3 (task 1.3, #7)

## Context

Stage 1 only needs Gmail, but Stage 2 adds Outlook (Microsoft Graph), IMAP/SMTP and form intake (task 2.7). Tests must never call Google. Sending must stay behind the review and consent checks, so not every caller should be able to send mail.

## Decision

- `api/app/domain/mail.py` defines a `MailProvider` protocol with `name`, `fetch_new(since)` and `send(message)`, plus frozen `InboundMessage` and `OutboundMessage` dataclasses.
- `GmailProvider` (`app/mail/gmail.py`) and `FakeMailProvider` (`app/mail/fake.py`, 15 synthetic emails) implement it. Ingestion (`app/services/ingest.py`) depends only on the protocol.
- Stored messages are unique per `(org_id, provider, provider_id)`.
- Only the send layer (`app/send`, task 1.5) may call `send()`. `tests/test_architecture.py` fails if anything outside `app/mail`, `app/cli` or `app/send` imports the providers, or if an API module calls `.send(`.

## Consequences

- Outlook and IMAP plug in without touching ingestion or the LangGraph flow.
- Tests and the demo run on `FakeMailProvider` with no network and no OAuth.
- Provider ids from different mailboxes can't collide.
- Provider-specific features (labels, Graph categories) need explicit extensions to the protocol rather than leaking into callers.
