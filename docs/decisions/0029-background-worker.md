# ADR 0029: A background worker, with the messages table as the queue

Date: 2026-12-29 · Status: accepted and built (task 2.5, #20)

- **Builds on:** [ADR 0006](0006-triage-hardening.md) (claims), [ADR 0027](0027-billing.md) (the cap)
- **Amended by:** [ADR 0035](0035-consent-and-send-rules.md) (with `--send-queued` it sends what reviewers queued), [ADR 0042](0042-extraction-webhook.md) (with `--push-extractions` it pushes checked extractions), [ADR 0046](0046-crm-sync.md) (with `--sync-crm` it tells the CRM of approved replies), [ADR 0047](0047-member-notices.md) (with `--send-notices` it emails our own members), [ADR 0048](0048-quickbooks-invoices.md) (with `--sync-invoices` it creates confirmed invoices)
- **Amends:** [ADR 0019](0019-retries-and-human-fallback.md), for the worker only

## Context

A timeout or connection failure was tried 3 times and then sent the message to `needs_human`. A long outage therefore emptied the inbox into the human queue.

## Decision

- **The queue is `messages`.** A waiting message is `new`. No Redis, no Celery, no migration. Claims make two workers safe.
- **`python -m app.cli.worker [--org ID] [--fetch]`**, one org per process. It looks for work every 5 s when idle and fetches every 60 s.
- **One loop: fetch when due, then at most one message.** A fetch error backs off the fetching only, and a model outage pauses the model calls only.
- **No retries inside a run** (`FlowDeps.defer_outages`). A timeout or connection failure releases the message to `new`. An invalid reply is still tried 3 times and then goes to a human.
- **Backoff:** 5 s, doubling to 5 min. A Retry-After header lengthens it, up to 1 hour. The next attempt after the pause is the probe.
- **Who is at fault:**
  - A rate limit, no connection, a 502, 503 or 504, a database error or an unusable knowledge base: no message can cause it. Nobody is blamed and the oldest message is the probe.
  - Anything else (a timeout on a sent request, a 500, a bug): the probe is the message that failed least. The first failed message gets a strike only if the very next attempt, on another message, succeeds. 3 strikes send it to `needs_human`. So failures in a row never add up.
- **Audit and output.** `worker.outage_started` (at once for a rate limit or no connection, else at the second failure in a row) and `worker.outage_ended`, both with the backlog size. Nothing for a tick that waits. A fetch that stores nothing writes no `mail.fetch` row. No message text or address is logged.
- **Cap.** `triage.capped` once when the cap is found, then only counted messages run until there is room. A message is counted once however often it is tried.
- **Stop.** SIGINT or SIGTERM lets the message or fetch in progress finish. A second signal stops at once; the claim then runs out with its lease.
- The one-shot commands, the public demo and the eval keep ADR 0019's behaviour. The worker never approves or sends.

## Consequences and limits

- After a timeout-type outage the probe that succeeds may not be the oldest message; the rest then run oldest first.
- Strikes are kept in memory. A restart forgets them, and two workers count separately.
- A message that fails while no other message is waiting stays `new` and is tried every 5 minutes at most.
- A rate limit that only one message can trigger (too large for a per-minute token limit) would be read as provider-wide and hold the queue.
- During a timeout-type outage each probe may take a different message, and a claimed message is counted against the cap before it is processed.
- A new process at the cap, and each extra worker, writes its own `triage.capped` row.
- One thread: a slow model call delays the next fetch by up to its timeout.
- Failed probes and failed fetches keep their `triage.failed` and `mail.fetch_failed` rows, at most one per pause.
- **Not built:** document extraction in the worker (`app.cli.extract` stays manual), a hosted worker (the public demo runs none) and a web page for the queue.
