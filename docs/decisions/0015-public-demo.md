# 0015 — Public demo: its limits, and expiry that deletes audit rows

- **Status:** Accepted
- **Date:** 2026-12-13, task 2.21 (#83)
- **Builds on:** [ADR 0004](0004-synthetic-data-only.md)

## Context

The v1 demo lets anyone type an email, without an account, on free hosting and a free model tier.

## Decision

**Visitors.** `DEMO_MODE=true` turns unauthenticated access on; it is off by default. Each visitor gets a new org with a random id (`demo_sessions`), held in a cookie signed with `DEMO_SECRET`. The existing org scoping keeps visitors apart.

**Limits.** `demo_usage` holds one row per accepted email, with a keyed hash of the IP address. Under one lock, an email is refused when:

| Limit | Default | Over the last |
|---|---|---|
| Emails | 25 | 24 hours |
| Model requests, 3 counted per email (the account allows 100 a day) | 75 | 24 hours |
| Tokens (`gpt-oss-20b` free tier is 200K a day) | 140,000 | 24 hours |
| Tokens (free tier is 8K a minute) | 7,500 | minute |
| Emails per visitor | 5 | hour |

An email reserves 3,500 tokens, replaced by the real usage afterwards.

**Request limits** (added 2026-12-14). The model account allows **10 requests a minute and 100 a day**, both seen as a 429 during the eval; this ADR first assumed only the token limits mattered, and set 40 emails a day. The daily request limit is the binding one: the cap is now 25 emails, and a separate guard counts every email as 3 requests against 75, so raising the email cap alone cannot pass it. An email may use fewer, and the guard does not count them back. The eval shares the account, so on a day it runs the demo can get a 429 before its own cap. A minute: an email makes up to 3 calls, so 3 emails a minute fit. The token limit already holds that: at the smallest measured email (1,428 tokens), a fourth is refused. There is no separate request counter. A failed run keeps its reservation. Each call is capped at 1,024 output tokens, and a rate-limit error from the provider is reported to the visitor, never retried.

**Measured.** One email cost 1,428 to 2,491 tokens (median 1,499; bodies of 66 to 1,219 characters) on `gpt-oss-20b`, reasoning effort `low`. The longest accepted body, 2,000 characters, was not measured, so 3,500 is reserved: 25 emails at that size are 44% of a day's free tokens. Details: [deploy.md](../deploy.md#limits).

**Hosting.** One Render free web service built from `api/Dockerfile`, with Neon for Postgres. The container migrates and loads the samples on each start.

**Expiry.** A visitor's org is inaccessible after 24 hours and its data is deleted once the app is next awake. The session row, which holds only a random id and two times, stays for 7 days and the org is swept again each time, so that rows written by a run that finished late go too. A visitor being purged is locked, so two sweeps do not collide, and one that fails is recorded and retried.

**Audit of the demo itself.** Starting a session, reserving and settling usage, and purging each write a row. Usage rows carry no visitor link. A refused email changes nothing and writes none, so that abuse cannot grow the audit log.

**The audit exception.** Everywhere else, audit rows are never deleted. Expiry deletes the visitor's audit rows too, because they quote model output about what the visitor typed, and masking does not cover names. One `demo.purge` row with counts only remains.

`services/demo.purge_org` is the only code that does this. It refuses any org that is not an expired row of `demo_sessions`, and those rows are only made with a new random id.

**The page and its API.** In demo mode the app serves one page and `/demo/*`, and nothing else but `/health`: the review API, its dev identity and the API docs are not mounted, and no route sends. The cookie is `HttpOnly`, `Secure` and `SameSite=Lax`. Everything a visitor types (email, edited draft, reasons, corrected vendor and document number) is masked before it is stored or sent to a model. Bodies over 32 KB are refused. The page builds no HTML from data and sets a `default-src 'none'` content policy.

**Masking limits, accepted for v1.** Email addresses and phone numbers are masked by pattern. Names and street addresses are not, and some forms are missed, such as `jane (at) example.com`. The demo accepts this: the page asks for made-up data only, and a visitor's data is deleted on expiry. Better masking is [#88](https://github.com/cindy12651269/ai-inbox-assistant/issues/88), in v2.

**Masking scope, decided in [#88](https://github.com/cindy12651269/ai-inbox-assistant/issues/88).** In scope: addresses and numbers written in the usual forms. Out of scope, still accepted: spelled-out forms (`jane (at) example.com`), numbers split by separators other than space, `-`, `.`, `,` or `*`, and names and street addresses. The demo's other protections (made-up data only, expiry, nothing sent) carry that risk. Two behaviours are kept on purpose: the document-number correction field stores what the visitor types, even a number written like a document number (`PO-2030-5501`), and it is never sent to a model; and a typed invoice number such as `INV-2026-0981` is masked in an email because it reads as a phone number (over-masking is the safe direction).

**Samples.** The attachments are read once, by `python -m app.cli.seed_public_demo`, into the shared org `demo-shared` (not the command line's default, because all of it is public), which also holds the knowledge base. Each visitor gets a copy to review; the knowledge base is shared and read-only. At most 100 sessions are made a day, and each may open a sample file 20 times, which bounds what strangers can make the database hold.

## Consequences

- Audit rows have no `org_id` column, so they are matched by the ids of the org's own objects and by an `org_id` in their payload.
- The database host's history and the model provider's logs can keep copies a little longer.
- Limits count emails as they arrive, so a failed run uses up a place.
- One person can use up the day's sessions or emails for everyone. The demo accepts that; it cannot be billed.
- Behind a proxy, `DEMO_PROXY_HOPS` must match the host, or every visitor shares one hourly limit.
- An IPv6 address counts as its /64 for the per-visitor limit.

**Caps are counted under the lock (#88).** The session cap and the download cap used to count before they wrote, so requests arriving together could overshoot them. Both now take the same advisory lock as the email limits (`demo.lock`) before counting, and hold it until the row that counts is committed. No schema change.
