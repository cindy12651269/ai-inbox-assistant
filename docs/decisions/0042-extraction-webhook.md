# ADR 0042: Checked extractions go to one webhook, through an outbox, signed and at least once

Date: 2027-01-02 · Status: accepted (task 2.10, #25)

- **Builds on:** [ADR 0008](0008-document-storage-and-ocr.md), [ADR 0009](0009-extraction-review.md) and [ADR 0013](0013-reopen-and-download.md) (which extractions are checked), [ADR 0029](0029-background-worker.md) (the worker)
- **Limits:** [ADR 0039](0039-automation-controls.md) (a pause does not stop this)

## Context

The fields of a document are of use only when they reach the customer's own system. That system is sometimes down, and a wrong or unchecked value there is worse than a late one.

## Decisions

### What is sent

- **Only an extraction that is `validated`, `approved` or `corrected`.** Never `needs_review` or `rejected`. `validated` means that no rule found a doubt, not that a person looked; the status is in the event, so that a receiver can treat it differently.
- **One event, `extraction.validated`:** event id, extraction id, version, status, document type and the six fields. Amounts are strings, as stored. No confidence, issues, reviewer, file name or message text. The body has no time of its own: the attempt's time is in a header.

### An outbox

- **A row in `extraction_deliveries` is written in the transaction that gives the extraction its status,** one per extraction version. Either both are stored or neither.
- **It holds ids, states, counts and times, no payload.** The extraction is read again right before each attempt. If its version or status changed, the delivery ends as `cancelled`.
- **Nothing is queued while no webhook is set up,** so older extractions are never sent.

### One address, from the environment

- `EXTRACTION_WEBHOOK_URL`, `EXTRACTION_WEBHOOK_SECRET` and `EXTRACTION_WEBHOOK_ORG_ID`: all or none, or the process does not start. Only who runs the server sets them; no page or route can, so no user can aim the server at an address.
- HTTPS only, and `http://` for localhost outside production. No user name or password in the address. Pages, logs and audit rows never hold the secret, and of the address at most the host.

### The signature

[Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md), symmetric: HMAC-SHA256 over `id.timestamp.body` with the key in `whsec_<base64>` (24 to 64 bytes), in `webhook-id`, `webhook-timestamp` and `webhook-signature: v1,<base64>`. Any library for it works. The id is the same on every attempt, the timestamp is the attempt's.

### Delivery: at least once

- **`worker --push-extractions`,** off by default, one delivery per step. It claims a row, commits, reads the extraction, and calls with no transaction open.
- **A claim left by a crash is tried again after 2 minutes.** The first call may have arrived, so **the same event can arrive twice**, and a receiver must drop an id it has seen.
- **10 seconds for the whole attempt,** name lookup included. Python cannot stop a call that is under way, so one that timed out here may still arrive. The specification recommends 15 to 30 seconds; the worker has one thread, so we took less.
- **Only 2xx is success.** A redirect is a failure and is not followed. The answer's body is never read.
- **Any failure is tried again** after 30 s, 5 min, 30 min, 2 h, 6 h and 15 h. The 7th failure, after about 24 hours, makes it `failed`.
- **A failed delivery waits for its own next attempt** while the others go on. Triage and queued replies get their turn after every attempt, so a dead receiver delays them by at most 10 seconds each time.

### Who sees and does what

- Every member sees the state, attempts and last time on the extraction page. **Only an owner may send a failed delivery again,** with the version the page showed, and only while the extraction is unchanged. It starts a new round of attempts with the same event id.
- **Audit:** `push.attempt` for each attempt (number, outcome, HTTP status or a code from a fixed list), `push.failed`, `push.cancelled` and `push.requeued`. The decision's own row says `push_queued`.

### Not stopped by a pause

The pause of ADR 0039 stops messages to contacts. This goes to the customer's own system and continues; the pause dialog says so. To stop it, stop the worker or run it without the flag: deliveries then wait.

### Schema

Migration `0020`, with row level security and grants as on the other tables, without DELETE. The code before it runs on the new schema and pushes nothing. The downgrade drops the table, and with it the deliveries still waiting.

## Limits

- **If a validated extraction is reopened after it was delivered, the receiver is not told** until it is approved or corrected again, which sends a new version. If it is then rejected, the receiver is never told. The page says so.
- Events can arrive out of order. A receiver should keep the highest `version` of an extraction.
- **Every process that gives an extraction its status needs the settings:** the API and `app.cli.extract`. One without them queues nothing, and that version is not sent later.
- After a change of address, what still waits goes to the new one. After a change of org, the old org's deliveries stay where they are.
- One secret at a time: to change it, let the receiver accept both for a while.
- `410`, `429` and `Retry-After` are treated like any other failure.
- Nothing warns anyone of a failed delivery but the page and the audit log.
- The public demo ignores the settings, has no route for this, and the worker refuses the flag there.
