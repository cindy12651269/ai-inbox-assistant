# 0022 — Tasks and Slack notifications

- **Status:** Accepted (plan approved by Cindy before implementation)
- **Date:** 2026-12-21, task 1.9 (#13)
- **Builds on:** [ADR 0020](0020-contact-memory.md) (same version and org-scoping pattern), [ADR 0007](0007-review-api-and-send-layer.md) (reviewer identity)

## Context

Urgent messages and to-dos need to reach people where they work. Slack is the channel; the notice must never carry the content of an email.

## Decision

**Table `tasks`** (migration 0009): `id`, `org_id`, `message_id` (nullable, FK), `kind` (`todo` | `callback` | `urgent`), `status` (`open` | `done` | `cancelled`), `title` (1 to 200 characters, stored masked), `urgency` (the triage levels), `dedupe_key`, `notified_at`, `created_by`, timestamps and `version`. CHECK constraints on `kind`, `status`, `urgency` and the title length. Unique `(org_id, dedupe_key)`: a NULL key may repeat, a key may not.

**Org scoping and versions.** Every service function takes `org_id`; another org's task is "not found". `PATCH /tasks/{id}` needs the `expected_version` the caller read: `UPDATE ... WHERE version = :expected` bumps it, and a stale one is HTTP 409.

**Urgent messages are tasks too.** When the flow rates a message `urgent`, it creates one task of kind `urgent` with `dedupe_key = "urgent:<message id>"`. The key is unique, so a rerun of the flow cannot make a second task, and so cannot notify twice. Its title is fixed text; nothing of the message is copied. Why not a column on `messages`: one table carries both kinds of notice, with one idempotency mechanism.

**Audit.** `task.create` and `task.update` record ids, kind, urgency, status, title length and the names of changed fields. Never the title.

**No delete.** Tasks are closed (`done`, `cancelled`), not removed. A delete endpoint would be a data-deletion change and needs its own review.

**Downgrade of 0009 refuses while any task exists** (like 0004 and 0008).

**Demo.** The tasks routes are not mounted in the public demo, and the demo purge deletes tasks before messages.

## Slack notifications (part 2)

**Content.** A notice is `New <kind> task <task id> (urgency: <level>) <link>` and nothing else. `domain.notify.notice_text` has no parameter for a title, subject, sender or body, so none can leak; the kind and urgency are enums. The link is `APP_BASE_URL/tasks/<id>` (`GET /tasks/<id>` exists; a web page replaces it in Stage 2). Without `APP_BASE_URL` there is no link.

**Secret.** `SLACK_WEBHOOK_URL` comes from the process environment only (Settings never opens `.env`). Only `https://hooks.slack.com/services/...` is accepted (no other host, port or credentials), checked at start-up with an error that does not echo the value. It is absent from `repr`, errors and audit rows, and redirects are not followed. httpx logs each request URL at INFO, so a log filter drops those records.

**Who is notified.** An urgent message (drafted or sent to a human) gets one `urgent` task and one notice, after its outcome is committed. A task added with `POST /tasks` gets a notice after its commit. With no `SLACK_WEBHOOK_URL`, nothing is created for urgent messages and nothing is sent: triage behaves as before.

**Once only.** The notice is claimed first (`notified_at`, committed) and then posted, so two runs cannot both send it, and the urgent task's `dedupe_key` stops a rerun from making a second one. A send that definitely failed (connection error, non-200) releases the claim, so a later call may retry. A timeout after the request was sent may have arrived, so the claim is kept: at most once rather than twice. The cost is that such a notice can be lost; the `notify.failed` row says `delivery_unknown`.

**Audit.** `notify.sent` for every notice, `notify.failed` otherwise: task id, kind, urgency, channel, HTTP status, reason. Never the text, the link or the URL.

**Failures never block intake.** `notify_task` and the urgent hook swallow every error after rolling back. Triage and `POST /tasks` succeed during a Slack outage.

**Naming.** The notifier's method is `post`, not `send`: it posts to the team, not to a contact, and the send-isolation test (ADR 0001) stays untouched.

## Consequences

- Part 1: table, rules, service, API. Part 2: the Slack notifier, wired to the flow and to `POST /tasks`.
- There is no LLM step that extracts to-dos from a message yet. Tasks come from reviewers (`POST /tasks`) and from the urgent marker. Extracting them with the model is a new flow step and a new eval: left for v2.
- Not built, for v2: retrying a notice after a failure (a later call may retry, but nothing schedules it), and Slack message threading or per-user mentions.
