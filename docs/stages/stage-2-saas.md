# Stage 2 — SaaS

**Milestone:** v1 and v2 (see [`SPEC.md`](../../SPEC.md)) · **Project:** Stage 2 — SaaS: Web App, Multi-tenancy, Billing, Integrations, Deploy

## Goal

Turn the backend into a product people can sign up for, pay for and share across tenants, and deploy a live demo.

**Acceptance:** a new user signs up, upgrades to Pro with a Stripe test card and sees the cap change; two test orgs can't see each other's data (automated test); the demo account works without connecting Gmail (preloaded data).

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 2.1 Next.js + shadcn/ui: inbox, detail, review, extractions, KB upload, audit log | #16 | #147–#153, #155–#159, this PR | Done |
| 2.2 Supabase Auth; org_id + RLS on every table | #17 | #140–#144, this PR | Done |
| 2.3 Stripe test mode: Free/Pro checkout, portal, webhooks, monthly usage cap | #18 | #161, #163, #164, #165, this PR | Done |
| 2.4 Usage dashboard: messages, LLM cost, eval accuracy | #19 | #167, this PR | Done |
| 2.5 Background queue: intake survives LLM outage, backlog processed on recovery | #20 | #169, this PR | Done |
| 2.6 Cache step results in Postgres; the review pause stays the pending draft | #21 | #171, #172, this PR | Done |
| 2.7 Outlook (Graph) and IMAP/SMTP providers; form webhook intake; dedup | #22 | this PR | Done |
| 2.8 CSV contact import with column mapping and preview | #23 | #187, this PR | Done |
| 2.9 Consent & send rules enforced at the send layer | #24 | #184, this PR | Done |
| 2.10 Push validated extractions to an external webhook | #25 | This PR | Done |
| 2.11 Automation controls: global pause, per-contact pause, opt-out | #26 | This PR | Done |
| 2.12 LLM provider switch: OpenAI / Claude / Ollama | #27 | this PR | Done (Claude tested with mocks only) |
| 2.13 HubSpot CRM sync behind CRMProvider | #28 | This PR | Done (not yet tried with a real HubSpot account) |
| 2.14 Invoices from extractions → QuickBooks Online sandbox | #29 | This PR | Done (not yet tried with a real sandbox company) |
| 2.15 Transactional email via Resend: magic link, invoice notice, daily digest | #30 | This PR | Done |
| 2.16 Node.js gateway (TypeScript + Express): verify webhook signatures, forward to FastAPI | #31 | #174, this PR | Done |
| 2.17 MCP server (TypeScript): search_inbox, get_draft, approve_draft, query_knowledge_base | #32 | #195 | Done |
| 2.18 AWS Terraform template in infra/ (not applied) | #33 | this PR | Done (validated, not applied) |
| 2.18b Azure: Entra ID app for Outlook, Sign in with Microsoft, Azure template (not applied) | #34 | #181, this PR | In progress: see below |
| 2.19 Deploy the public demo on free hosting | #35 | #90, this PR | Done |
| 2.20 README case study and demo walkthrough | #73 | #103 | Done |
| 2.21 Public demo app | #83 | #86, #87, this PR | Done |
| 2.22 CI regression gates on eval scores | #84 | this PR | Done (offline gates; prompt-change check and #71 left open) |

## Recommended order

v1 first ([`SPEC.md`](../../SPEC.md)):

1. 2.21 Public demo app (#83)
2. 2.19 Deploy (#35)
3. 1.10 Evaluation (#14)
4. 2.22 CI regression gates (#84)
5. 2.20 README case study (#73)

The web app, auth and billing (#16–#18) and the rest of Stage 2 are v2.

## Out of scope

- Applying the AWS or Azure templates (templates only, no running infrastructure).

## 2.18b: what still needs a Microsoft directory

There is no directory yet: it takes an Azure sign-up with a payment card. Until then #34 stays open and 2.18b is not ticked. If the sign-up never happens, this list is what is left.

- The two app registrations: web sign-in (with a client secret) and the Outlook device-code client.
- The Azure provider in Supabase (client id, secret, tenant URL, redirect URL).
- Live check of "Sign in with Microsoft", first with a throwaway user, including whether `xms_edov` arrives.
- Live checks of the Outlook provider left open in [ADR 0032](../decisions/0032-mailbox-identity.md).

The template needs no directory: CI validates it and it is not applied.

## Dev log

Each task PR adds an entry here: what shipped, key decisions, review findings and fixes, test count, how to verify.

### 2026-12-11 — Planning: demo-first order

Added the recommended order and task 2.20 (#73). No code changes.

### 2026-12-13 — Planning: v1 — Core release

A small demo page served by FastAPI replaces the Next.js app, auth and billing as the way to a live demo. Added tasks 2.21 (#83) and 2.22 (#84); rewrote #14, #35 and #73; closed #11 with its eval criteria moved to #14. No code changes.

### 2026-12-13 — 2.21 part 1: masking gaps closed before the public demo (#79)

`mask()` now catches addresses and numbers next to Chinese or Japanese text, joined to words or `_`, written with full-width characters, local `555-0134` numbers and non-ASCII addresses; UUIDs and hashes are left alone. Cutting text for a log no longer stalls on crafted input.

### 2026-12-13 — 2.21 part 2: demo limits and expiry

Migration `0007_demo` (`demo_sessions`, `demo_usage`), limits on emails and tokens, signed visitor cookies, deletion of expired visitors including their audit rows ([ADR 0015](../decisions/0015-public-demo.md)), a bounded output per LLM call, and `python -m app.cli.measure_demo` to measure tokens per email. No endpoints yet.

### 2026-12-13 — 2.21 part 3: the demo page

`DEMO_MODE=true` serves one page: submit an email, review the cited draft, check the sample attachments, see the audit log. `python -m app.cli.seed_public_demo` prepares it. Not deployed yet (2.19).

### 2026-12-13 — 2.19 deploy preparation

Measured token use and set the limits (40 emails a day, 3,500 reserved, 7,500 a minute). Added the start script, `render.yaml`, `scripts/smoke_demo.py`, [deploy.md](../deploy.md) and a CI job that builds the image and runs the demo against Postgres. Not deployed yet.

### 2026-12-14 — 2.19 demo live

Deployed at <https://ai-inbox-demo.onrender.com> (Render free, Neon free, Groq). `DEMO_PROXY_HOPS=3`. A cold first visit was usable after 50 seconds ([deploy.md](../deploy.md#cold-start)), now stated on the page. Recorded the accepted masking limits in [ADR 0015](../decisions/0015-public-demo.md).

### 2026-12-15 — 2.22 CI regression gates

`evals/gates.json` holds floors (and ceilings of 0 for wrong values that skip review) on the saved results and on the offline baselines run again (keyword classification, hashing retrieval). Pure scoring in `domain/eval_gates.py`, tests in `test_eval_gates.py` and `test_postgres_eval.py`, no new CI job and no model call ([ADR 0017](../decisions/0017-eval-gates.md)). Floors are the 2026-12-14 baseline minus one case; they need approval. Not done: failing on a changed prompt without a new recording, and the flaky render-timeout test (#71).

### 2026-12-17 — 2.20 README case study

README rewritten as Problem → Approach → Result with the numbers of `evals/report.md`, a demo walkthrough, setup steps (kept as reference) and the v2 roadmap; "Status: in progress" and the unbuilt modules are gone. The citation eval finished on 2026-12-17 (20/20 cases for both backends); its numbers and the known weaknesses are in the README, and `SPEC.md` is ticked.

### 2026-12-17 — 2.22 follow-up: deterministic gates

Ranking ties in the knowledge-base search are now broken by source and position, not by the random chunk id, which was the cause of the one-off `hybrid@0.15/mrr` failure ([ADR 0018](../decisions/0018-deterministic-ranking-ties.md)); floors unchanged. The render-timeout test waits 5 s instead of 1 s. Still open in #104: the prompt-change check.

### 2026-12-17 — 2.22 follow-up: prompt-change gate

`app/cli/eval_stale.py` recomputes the fingerprints of the saved classification and citation results from the current prompts and fails the normal `pytest` run when they differ (offline, no model call). Recorded model settings live in `evals/recorded.json`. Tests in `test_eval_gates.py` change each prompt and a setting and expect a failure ([ADR 0017](../decisions/0017-eval-gates.md)). Closes the last item of #104.

### 2026-12-21 — 2.21 follow-up: demo caps counted under the lock (#88)

The session cap (`demo_app.new_visitor`) and the download cap (`/demo/extractions/{id}/document`) now take the demo's advisory lock before counting and keep it until their row is committed; a refused request rolls back to let go of it. Tests: a Postgres test with 16 parallel new visitors against a cap of 3, a test that the lock is held until the transaction ends, and a refusal test at the point the session is made. Masking scope and the two kept behaviours are recorded in [ADR 0015](../decisions/0015-public-demo.md). No migration, no change to what the demo counts.

### 2026-12-23 — 2.2 part 1: org ownership

Migration `0010`: `audit_log.org_id` with a backfill that reports what it could not resolve, and `(id, org_id)` foreign keys so that no row can point into another org. It refuses to run over orphan or cross-org rows ([ADR 0025](../decisions/0025-tenant-isolation.md)). No RLS yet and no behaviour change. Tests in `test_org_ownership.py` (SQLite and Postgres). To go back: `alembic downgrade 0009` before reverting the code.

### 2026-12-23 — 2.2 part 2: the org of a session

`db/org.py` gives Postgres the session's org in every transaction, and every entry point binds it. `record()` now refuses a row with no org unless it is one of the four demo system actions. No RLS yet, no migration, no behaviour change. Tests: `test_org_context.py` (the setting across commit, rollback and a reused pooled connection) and `test_org_call_sites.py` (triggers that refuse a write for any org but the bound one).

### 2026-12-23 — 2.2 part 3: the app's database role

Migration `0011` creates `inbox_app` with its grants and default privileges; `MIGRATION_DATABASE_URL` carries the owner for Alembic only. The CI image job now starts the demo both ways, with one owner URL and then switched to `inbox_app`. The live demo is unchanged until the steps in [deploy.md](../deploy.md#6-the-apps-own-database-role-required) are done. Tests in `test_app_role.py`.

### 2026-12-23 — 2.2 part 4: row level security

Migration `0012` reruns the audit backfill, then enables and forces RLS with one policy per org table and three on `audit_log`. In production, `start.sh` and the app refuse a role that would ignore it. Tests in `test_rls.py` run as `inbox_app`: cross-org reads and writes on every table, the catalog of protected tables, the role check before migration, downgrade; `test_app_role.py` runs the demo from seed to expiry under the policies. Operating it and undoing it: [deploy.md](../deploy.md#6-the-apps-own-database-role-required).

### 2026-12-23 — 2.2 part 5: sign-in

Migration `0013` adds `orgs` and `members`. The review API takes Supabase access tokens (`auth/tokens.py`), with org and role from `members`; `python -m app.cli.create_org` adds them. In production it needs `SUPABASE_URL`; the public demo does not. Tests in `test_auth.py` use keys made in the test, no Supabase project. Setup: [deploy.md](../deploy.md#7-sign-in-for-the-review-api-supabase).

### 2026-12-24 — 2.2 part 6: sign-in is the only identity

The temporary header identity of 1.5 and its setting are gone: a request without a valid Supabase token is 401 in every environment. The JWT check allows 10 seconds of clock difference. `scripts/check_sign_in.py` checks a real project against a fresh local database. No migration; the public demo is unaffected. Tests in `test_auth.py`: every review endpoint refuses the old headers, and both sides of the leeway. Closes #17. The sign-in screen is #16.

### 2026-12-25 — 2.1 part 1: token before body (#145)

A malformed body to the drafts, extractions, memories or tasks endpoints is now answered 401 without a valid token and 503 when the signing keys are unavailable; with a good token the answer is as before. The check runs off the event loop. No migration; the public demo is unaffected. Tests in `test_auth.py`. The plan for #16 is in [plans/2.1-web-app-plan.md](../plans/2.1-web-app-plan.md).

### 2026-12-25 — 2.1 part 2: /me and the inbox API

`GET /me` (org, role, mail provider), `GET /messages` (newest first, keyset cursor, no bodies) and `GET /messages/{id}` (body, draft id, attachments). Signed-in only, scoped to the org, not mounted in the public demo. No migration. Tests in `test_inbox_api.py`, on Postgres as `inbox_app`.

### 2026-12-25 — 2.1 part 3: the audit API

`GET /audit` (newest first, keyset cursor, filters by action and entity) lists the org's rows only, never system rows. Of the payload it shows an allow-list per action (`domain/audit_view.py`): statuses, category, urgency, outcome, flags, counts, valid. An unknown action or key shows nothing. No migration, not mounted in the demo. Tests in `test_audit_api.py`.

### 2026-12-25 — 2.1 part 4: web scaffold

`web/` is a Next.js app (App Router, Tailwind, shadcn/ui, Node 24, exact versions, lockfile) with a nonce-based Content-Security-Policy, a lint ban on raw HTML, a server-only `API_URL` and Vitest tests; CI has a `web` job ([ADR 0026](../decisions/0026-server-side-access.md)). No sign-in and no API call yet. TypeScript 6 and ESLint 9, not the newest majors: Next.js's lint rules do not support TypeScript 7 or ESLint 10.

### 2026-12-25 — 2.1 part 5: sign-in

The web app signs in with email and password, keeps the session in HttpOnly cookies, shows org, role and mail mode from `GET /me`, sends 401 to sign-in with a same-site `next`, and shows clear 403 and 503 messages. `python -m app.cli.local_web` runs the API on its own local database `inbox_web`. Tests: `web/tests/session.test.ts` (two users, cookies, refresh, sign-out), `next-path.test.ts` and `api/tests/test_local_web.py`. No migration, `render.yaml` unchanged. The browser end-to-end test is part 6.

### 2026-12-25 — 2.1 part 6: browser tests

Playwright runs the built web app against the real API on its own database `inbox_e2e`, with fake mail, baseline models and a stand-in for Supabase Auth that signs with the test key (`api/tests/e2e_server.py`, test only). CI has an `e2e` job. Tests in `web/e2e/sign-in.spec.ts`: sign-in and sign-out, cookies that scripts cannot read, nothing in browser storage, a user of no org, and no redirect to another site. A sign-in against the real Supabase project was checked by hand after part 5. No migration; no app code changed.

### 2026-12-25 — 2.1 part 7: inbox and message detail

The home page lists the org's messages newest first, with draft status, urgency and guardrail flags and an "Older" page link; `/messages/{id}` shows the sender, subject, body and attachment names. All outside text is plain text, links are built from ids only, and an id that is not a UUID never reaches the API. Tests: `web/tests/inbox.test.ts` and `web/e2e/inbox.spec.ts`. No migration, no API change.

### 2026-12-25 — 2.1 part 8: draft review

`/drafts/{id}` shows the message, the guardrail reasons and flags to tick, the original AI draft beside the edit box and the cited passages. Approve, save-edit-and-approve and reject go through a Server Action; none of them sends. The reviewer's text stays on the page after any refusal: a version conflict shows the current draft beside it, a flag raised by the edit is added to the boxes to tick, and an ended sign-in offers a new tab. Tests: `web/tests/decide.test.ts` and `web/e2e/review.spec.ts` (two reviewers, ended sign-in). No migration, no API change. Found on the way: the audit log refuses a reviewer whose UID has no letter a–f (it looks like a phone number), so approving a flagged draft fails for them; about one random UID in a million, listed in the 2.1 follow-up issue.

### 2026-12-25 — 2.1 part 9: send, reconcile, resolve

An approved, edited or failed draft gets a send button with a confirmation; every outcome of the send layer is shown (sent, already sent, deferred, blocked, failed, unknown, refused, unclear). An unknown send offers Reconcile and Resolve, never Send, and nothing is retried. `DraftDetail` gained `reply_subject`; no other API change and no migration. Tests: `web/tests/send-actions.test.ts`, `web/e2e/send.spec.ts` (7, with fake mail) and one assertion in `test_api.py`. The plan's happy path ends at the audit page, which is part 13; the test gets that step then. How to try each outcome by hand: [web/README.md](../../web/README.md#try-every-send-outcome-by-hand).

### 2026-12-25 — 2.1 part 10: extraction review and download

`/extractions` lists one status at a time (the review queue by default); `/extractions/{id}` shows each field with its confidence and page, the validation issues and what was first read, and offers approve, correct, reject and reopen. Attachments of a message link to their extraction. The file is downloaded through the web app, as an attachment only. A refusal or conflict keeps what was typed. `local_web` (and so the browser tests) now reads the sample attachments with Tesseract, which the `e2e` CI job installs. No migration and no API endpoint change. Tests: `web/tests/extraction-actions.test.ts`, `web/e2e/extractions.spec.ts` and `test_local_web.py`.

### 2026-12-25 — 2.1 part 11: knowledge base API

`GET /kb/documents` (name, date, chunk count; any reviewer) and `POST /kb/documents` (owner only; `.md`/`.txt`, UTF-8, at most 200,000 bytes and 50 documents per org, the same name replaces). Nothing is stored for a bad file or a failed embedding, and no answer or audit row quotes the file ([ADR 0014](../decisions/0014-knowledge-base-storage.md)). `kb.ingest` names the reviewer. Not mounted in the public demo. No migration, no grant or RLS change. Tests: `test_kb_api.py` (SQLite and Postgres as `inbox_app`) and `test_demo_app.py`.

### 2026-12-26 — 2.1 part 12: knowledge base page

`/knowledge-base` lists the documents (name, first added, chunks) for any reviewer and offers an owner the upload; the API still decides. The page says before the upload that the same name replaces the old file. A name that cannot go into a header and a file over 200,000 bytes are stopped in the browser (Next refuses a Server Action body over 1 MB, which stays as it is) and again in the action. A refused file stays chosen. The browser-test stand-in gained a reviewer-role user (test only). No API, migration or permission change. Tests: `web/tests/kb-actions.test.ts` and `web/e2e/knowledge-base.spec.ts`.

### 2026-12-26 — 2.1 part 13: audit page, accessibility and mobile

`/audit` lists the org's audit rows newest first (time, action, entity, actor, model, tokens, cost, latency and only the details the API allows), with exact-match filters for action and entity. axe (`@axe-core/playwright`, test only) finds no violation on any page or the send dialog, and no page scrolls sideways at 375 px or at desktop width. The happy-path browser test now ends on the audit page. README and `SPEC.md` updated. No API, migration or permission change. Tests: `web/e2e/accessibility.spec.ts` and `send.spec.ts`. Closes #16.

How to verify: [web/README.md](../../web/README.md).

### 2026-12-26 — 2.3 part 1: billing schema

Migration `0014`: `usage`, `subscriptions` and `stripe_events` with forced RLS, and `create_own_org`, the one way the app's role can make an org (for the signed-in user, as its owner) ([ADR 0027](../decisions/0027-billing.md), [plan](../plans/2.3-billing-plan.md)). Nothing calls it yet: no behaviour change. Tests: `test_billing_schema.py` (also under an owner that is neither superuser nor `BYPASSRLS`), `test_rls.py`, `test_app_role.py`, `test_migrations.py`. To go back: `alembic downgrade 0013`, which refuses while there are subscriptions or usage.

### 2026-12-26 — CI timing tests

Two wall-clock tests failed `main` once each on single samples, which held back a deploy. Every such test now takes the fastest of up to 3 runs (`api/tests/timing.py`), with the same limits. Test-only change.

### 2026-12-26 — 2.3 part 2: the monthly cap

Triage counts each message once against its org's cap (Free 50, Pro 1,000) and stops calling the model at the cap; the message stays `new` ([ADR 0027](../decisions/0027-billing.md)). `app.cli.triage` shows `capped=N`. No migration. The public demo is not metered. Tests: `test_billing.py`, `test_triage_cap.py` (SQLite and Postgres as `inbox_app`), `test_demo_app.py`.

### 2026-12-26 — 2.3 part 3: billing API and webhook

`GET /billing`, `POST /billing/checkout` and `/billing/portal` (owner), and `POST /billing/webhook` (signature only). Test-mode keys and events only; not mounted in the demo. No migration ([ADR 0027](../decisions/0027-billing.md)). Tests: `test_billing_api.py` with a fake gateway and real signature checks; no call to Stripe.

### 2026-12-28 — 2.3 part 3: review fixes

An org that cancelled could not upgrade again for 24 hours: completing Checkout cleared the stored session id, so Stripe replayed the paid session. The id is now kept, and idempotency keys change with their inputs ([ADR 0027](../decisions/0027-billing.md)). `can_upgrade` is false for `incomplete`, `unpaid` and `paused`. New tests: the real gateway over a stub HTTP client, and the API and webhook on Postgres as `inbox_app`.

### 2026-12-28 — 2.3 part 4: sign-up and org creation

A new user signs up at `/sign-up`, creates their organization and lands in an empty inbox as its owner: `POST /orgs` over `create_own_org` ([ADR 0027](../decisions/0027-billing.md)). No migration; not mounted in the demo. Tests: `test_orgs_api.py` (SQLite and Postgres as `inbox_app`), `test_orgs_domain.py`, vitest, `e2e/sign-up.spec.ts`. Hand test: [deploy.md](../deploy.md#billing-and-sign-up-by-hand-local-only).

### 2026-12-28 — 2.3 part 5: billing page and inbox notice

`/billing` shows the plan, the use and the UTC month to every member; an owner gets Upgrade and Manage. At the cap the inbox says how many messages wait. `GET /billing` gained `waiting` and `configured`; the CSP's `form-action` allows Stripe's two hosts ([ADR 0027](../decisions/0027-billing.md)). `app.cli.seed_cap` fills an org for the hand test. No migration. Tests: `test_billing_api.py`, `test_seed_cap.py`, vitest, `e2e/billing.spec.ts` with a stand-in that sends signed webhooks. Hand test: [deploy.md](../deploy.md#billing-and-sign-up-by-hand-local-only).

The hand test passed on 2026-12-28 in Stripe test mode.

### 2026-12-29 — 2.4: usage dashboard

`GET /usage?month=YYYY-MM` adds up the org's `llm.call` and `embedding.call` audit rows in SQL, per UTC day and model; `/usage` shows them with a month picker, an SVG chart, tables and the eval results ([ADR 0028](../decisions/0028-usage-dashboard.md)). An unknown cost or token count is counted apart, never as 0. The API image has no `evals/`, so a tested copy of the main numbers ships in `app/fixtures/`. No migration or permission change; not mounted in the demo. Tests: `test_usage.py` (SQLite and Postgres as `inbox_app`), `test_demo_app.py`, `web/tests/usage.test.ts`, `web/e2e/usage.spec.ts` and `accessibility.spec.ts`.

### 2026-12-29 — 2.5: background worker

`python -m app.cli.worker [--org ID] [--fetch]` keeps triaging an org's `new` messages. During a model outage they stay `new`, model calls back off (5 s to 5 min) and the backlog runs when a probe succeeds; a message that fails while others succeed goes to `needs_human` after 3 strikes ([ADR 0029](../decisions/0029-background-worker.md)). Part 1 (#169): the rules and the loop. Part 2: the command and docs. No migration; the one-shot commands and the demo are unchanged. Tests: `test_queue_rules.py`, `test_worker.py` (SQLite and Postgres as `inbox_app`, two workers on Postgres), `test_worker_cli.py`.

### 2026-12-29 — 2.6 part 1: the step table

Migration `0015` adds `triage_steps`, one row per message and step, for the model outputs of a run that has not stored its outcome yet: org-bound to its message, forced RLS, and `SELECT, INSERT, UPDATE, DELETE` for `inbox_app` on this table only. The demo's expiry deletes these rows before the messages. Nothing reads or writes the table yet: no behaviour change. The approved plan caches step results without a LangGraph checkpointer; the task's wording and the ADR follow in part 3. Tests: `test_triage_steps_schema.py` (as `inbox_app`), `test_rls.py`, `test_app_role.py`, `test_migrations.py`, `test_demo.py`. To go back: `alembic downgrade 0014`, which drops the rows; only model calls are repeated. Code from before `0015` keeps running on the new schema, but `start.sh` cannot restart it until the downgrade.

### 2026-12-30 — 2.6 part 2: the key rule and the step store

`domain/step_key.py` hashes everything a model call depends on; each provider says which endpoint and settings it uses. `services/triage_steps.py` reads and writes `triage_steps` in its own sessions: a failed or invalid read is a miss, and a write checks the run's claim and stores the step and its audit rows in one transaction. Not wired in: no behaviour change, no migration. Tests: `test_step_key.py` and `test_triage_step_store.py` (SQLite and Postgres as `inbox_app`).

### 2026-12-30 — 2.6 part 3: step results are reused

The triage flow stores each valid model output with its `llm.call` rows and reuses it on the next run of the same call, so a run after a failure calls the model only for what is missing. Rows are deleted with the outcome. A reused step is audited as `triage.step_reused`, and a worker run that asked the model nothing is neutral. No LangGraph checkpointer; the task is reworded ([ADR 0030](../decisions/0030-step-cache.md)). On in the worker and the one-shot commands, off in the public demo and the eval. No migration. Tests: `test_triage_step_cache.py` (SQLite and Postgres as `inbox_app`) and `test_demo_app.py`.

### 2026-12-30 — 2.16 part 1: webhook gateway with Stripe

`gateway/` (Express, strict TypeScript, Node 24) checks Stripe's signature on the raw bytes and forwards them to `/billing/webhook`, which checks it again. One provider table, fixed upstream, header allow-list, body, time and rate limits, four-field logs, a non-root image and an optional Compose service. CI has a `gateway` job. No migration, no API change, not deployed. Tests: `node --test` in `gateway/`, and `api/tests/test_gateway_e2e.py` from the gateway to the real app.

### 2026-12-30 — 2.16 part 2: the other verifiers and the docs

Verifiers for our own form scheme, Twilio, Vapi and QuickBooks, each off until configured; the API has no endpoint for them yet. Twilio and QuickBooks sign no timestamp, so their endpoints must deduplicate by event id ([ADR 0031](../decisions/0031-webhook-gateway.md)). Twilio is checked against `twilio-node`'s test values, QuickBooks against Intuit's Java SDK's. No real callback from any of the four has been tried. How to run it: [gateway/README.md](../../gateway/README.md).

### 2026-12-30 — 2.7 part 1: one ingest path, reply only from the receiving mailbox

`messages.provider` now holds the mailbox identity, and `send_draft`, `reconcile` and `resolve_send` refuse any other mailbox, an unknown one and a message that is not mail, before consent or a claim ([ADR 0032](../decisions/0032-mailbox-identity.md)). `fetch_and_store` is split so that forms can use `store_messages`. `fetch` and `worker --fetch` follow `MAIL_PROVIDER` and now need it set to `gmail`. No migration. Tests: `test_send_mailbox.py`, `test_mail_contract.py` (fake and Gmail) and a mailbox switch in `test_send_properties.py`. Next: IMAP/SMTP, Outlook, form intake.

### 2026-12-30 — 2.7 part 2: IMAP and SMTP

`MAIL_PROVIDER=imap` reads and sends through any IMAP and SMTP mailbox, with TLS always verified ([ADR 0032](../decisions/0032-mailbox-identity.md), settings in [deploy.md](../deploy.md#mailboxes-local-only)). `not_sent` is refused for it, in the API and the web page. `reconcile_sends` counts the drafts of another mailbox as `refused`. No migration, no new dependency. Tests run against an in-memory server: `test_imap_smtp.py` and the contract suite. Not tried against a real server.

### 2026-12-30 — 2.7 part 3: Outlook

`MAIL_PROVIDER=outlook` reads and sends a personal Microsoft mailbox through Graph; `python -m app.cli.outlook_auth` signs in with a device code ([ADR 0032](../decisions/0032-mailbox-identity.md), settings in [deploy.md](../deploy.md#mailboxes-local-only)). A reply goes to the stored sender only, and a draft that could not be prepared is deleted. No migration, no new dependency. Tests run against an in-memory Graph: `test_outlook.py` and the contract suite. Not tried against Microsoft; that needs #34.

### 2026-12-30 — 2.7 part 4: web forms and dedup

`POST /intake/form` stores a signed web form once, however often it arrives: by its id, and by the same text from the same sender within 10 minutes; 5 an hour per sender and 60 per org ([ADR 0032](../decisions/0032-mailbox-identity.md), settings in [deploy.md](../deploy.md#mailboxes-local-only)). Form messages are never sent to and have no contact memory. No migration, no new dependency. Tests: `test_intake.py` (with parallel submissions on Postgres as `inbox_app`), shared signature vectors for the API and the gateway, and a form through the gateway.

### 2026-12-30 — 2.7 follow-up: IMAP downloads, Outlook drafts

An IMAP fetch downloads only the messages that are not stored yet (the worker fetches every 60 s). Outlook deletes the unsent draft when `/send` is definitely refused, and asks for the attachment `id` it reads. `.env.example` lists the new setting names.

### 2026-12-30 — 2.18b part: Outlook live check

`python -m app.cli.outlook_check`: `prepare` records audited consent for one test address, `verify` reads from Graph what ADR 0032 left open (the id after sending and after a move, the property search, the conversation, the recipients). It only reads from Microsoft and refuses outside `APP_ENV=development` with `MAIL_PROVIDER=outlook`. Steps in [deploy.md](../deploy.md#live-check-of-the-outlook-provider-by-hand-needs-the-app-registration). Tests in `test_outlook_check.py` against the fake Graph; not run against Microsoft. No migration. Part of #34.

### 2026-12-30 — 2.18b part: Azure template

`infra/azure/` (Terraform, [ADR 0034](../decisions/0034-azure-template.md)): the API on Container Apps, PostgreSQL Flexible Server with no public address, and a migration job. CI runs `fmt`, `init -backend=false` and `validate`; nothing is applied. The job's script was run by hand with the API image against a local Postgres whose admin was neither superuser nor BYPASSRLS. No application code and no migration. Part of #34.

### 2026-12-30 — 2.18b part: Sign in with Microsoft

A button on the sign-in page, off by default, with a start route and a callback ([ADR 0033](../decisions/0033-microsoft-sign-in.md), setup in [deploy.md](../deploy.md#8-sign-in-with-microsoft-needs-a-microsoft-directory)). Settings: `MICROSOFT_SIGN_IN`, `APP_ORIGIN`. The billing hand test now turns the Azure provider off before Confirm email. Tests in `web/tests/microsoft.test.ts` and two browser tests against the stand-in. No API change and no migration. Not run against Microsoft. Part of #34.

### 2026-12-31 — 2.9 part 1: rules, a second consent check, the architecture test

Consent and opt-out are read again after the claim, right before the provider call; revoked by then is `send_failed`, reported as blocked ([ADR 0035](../decisions/0035-consent-and-send-rules.md)). An unknown contact time zone blocks instead of crashing the send, and three frequency retry times are corrected. The architecture test now catches aliases, new SDKs, private adapter calls and second senders, with one snippet per bypass. No migration; `tzdata` is a new dependency. Tests: `test_consent.py`, `test_send_layer.py`, `test_architecture.py`, and the revocation race on Postgres in `test_postgres_concurrency.py`. Part of #24.

### 2026-12-31 — 2.9 part 2: queued sends

A send pressed in quiet hours or at the frequency limit is queued and leaves later without a second press, through every check again ([ADR 0035](../decisions/0035-consent-and-send-rules.md)). `python -m app.cli.worker --send-queued` sends it, off by default; reviewers can cancel it, and it expires 24 hours after it was due. Migration `0016` adds six nullable columns to `drafts`; grants and policies are unchanged. The page says before the confirmation that the reply may leave later, and after it whether a worker seems to be missing. Tests: `test_send_queue.py` (SQLite, and Postgres as `inbox_app`), the races in `test_postgres_concurrency.py`, `test_send_properties.py`, `test_migrations.py`, `test_api.py` and the browser test in `web/e2e/send.spec.ts`. Not tried with a real mailbox.

### 2026-12-31 — 2.1 follow-up: reviewer refs with digit-only ids (#154)

A `reviewer:<uuid>` audit ref is stored whole even when the UUID has no letter a–f; before, it was refused as PII and that reviewer could not approve a flagged draft. Only the prefix `reviewer:` with a full canonical UUID is accepted. Tests in `test_ids.py` and `test_audit.py`.

### 2026-12-31 — 2.12: Claude provider

`LLM_PROVIDER=anthropic` joins `openai`, `ollama` and `baseline`, with the same interface and schema validation; `llm.call` rows now record the provider ([ADR 0037](../decisions/0037-llm-provider-switch.md); README has the switch and the self-hosted setup). No migration. Tests: `test_llm_contract.py` (every provider, mocked transports), `test_llm_providers.py`, `test_architecture.py`. Never run against the Claude API.

### 2026-12-31 — 2.18: AWS template

`infra/aws/` (Terraform, [ADR 0038](../decisions/0038-aws-template.md)): the API on ECS Fargate behind an HTTPS load balancer, RDS PostgreSQL 16 in private subnets, and a one-off migration task. CI's `terraform` job now checks both folders; nothing is applied and no AWS account exists. Costs and deployment notes are in `infra/README.md`. No application code and no migration.

### 2026-12-31 — 2.8 part 1: rules, migration and API of the contact import

`POST /contacts/import/columns`, `/preview` and `/contacts/import` read a CSV, show what it would do and do exactly that ([ADR 0036](../decisions/0036-csv-contact-import.md)). Owner only; not in the demo. Migration `0017` adds name, phone and last interaction to `contacts`; grants and policies are unchanged, and the downgrade refuses while they hold data. 2,000 rows hold the contact locks for about 0.3 s locally. Tests: `test_contact_import.py` (rules, and any input at all), `test_contact_import_api.py` (SQLite, and Postgres as `inbox_app`), `test_postgres_contact_import.py` (locks and races) and `test_migrations.py`. No page yet. Part of #23.

### 2026-12-31 — 2.8 part 2: the Contacts page

`/contacts` takes an owner through the import: file, columns, preview, confirmation, result ([ADR 0036](../decisions/0036-csv-contact-import.md)). Consent gained and lost is counted in the preview and repeated next to the box to tick; rows with errors that hold a "no" or an opt-out are marked. If the contacts changed since the preview, nothing is stored and a new preview is shown. `next dev` no longer prints the arguments of Server Functions, which held passwords and would now hold contacts. No migration. Tests: `web/tests/contact-import.test.ts` and `web/e2e/contacts.spec.ts` (the flow, a changed contact, keyboard only), and the axe checks at both widths. To try it, run the web app locally and import `testdata/contacts.csv`.

### 2027-01-01 — 2.17: MCP server

`mcp/` gives an MCP client four tools: `search_inbox`, `get_draft`, `approve_draft` and `query_knowledge_base` ([ADR 0041](../decisions/0041-mcp-server.md), setup and hand test in [mcp/README.md](../../mcp/README.md)). An approval needs the person's yes in a dialog that shows the recipient and the full text, and never sends. New in the API, and not in the demo: `GET /messages?q=`, `POST /kb/query`, and `via: mcp` in the approval's audit row; the access log no longer holds queries. No migration. Tests: `mcp/test/` (a fake backend, both protocol versions), `test_mcp_e2e.py` (the built server against the real API), `test_kb_query_api.py`, `test_inbox_api.py`. Not tried in Claude Desktop yet.

### 2027-01-01 — 2.11: pause, opt-out, and remembered revocations

Any member can pause all sending or one contact, and opt a contact out for good; only an owner resumes the org ([ADR 0039](../decisions/0039-automation-controls.md)). Nothing leaves while paused, queued replies wait and still expire, and a pause or opt-out is seen right up to the provider call. A "no" in a CSV import is now stored, and a later file cannot grant that channel again. Migration `0018` adds `org_automation` and four columns on `contacts`; restart the API and the workers after it, because the code before it ignores a pause. Tests: `test_automation.py` (SQLite, and Postgres as `inbox_app`), `test_postgres_automation.py` (locks and races), `test_send_properties.py`, `test_contact_import*.py`, `test_migrations.py`, `web/tests/automation.test.ts` and `web/e2e/automation.spec.ts`. Not in the demo.

### 2027-01-01 — 2.9 follow-up: is a send worker running, and why did a reply not leave (#186)

`worker --send-queued` leaves a sign of life once a minute, and the draft page says whether one is running or since when none was seen. It tries the SMTP login at its start, without sending anything. The audit page shows why a send was blocked, queued or ended, as a code from a fixed list ([ADR 0035](../decisions/0035-consent-and-send-rules.md)). Migration `0019` adds `send_workers`. Tests: `test_send_worker.py`, `test_audit_api.py`, `test_architecture.py`, `web/tests/send-actions.test.ts` and the browser tests. Not tried with a real mailbox.

### 2027-01-02 — 2.10: validated extractions go to a webhook

An extraction that is validated, approved or corrected is queued in the same transaction and posted to one address by `worker --push-extractions`, signed after the Standard Webhooks specification ([ADR 0042](../decisions/0042-extraction-webhook.md), setup in [deploy.md](../deploy.md#push-validated-extractions-to-a-webhook)). Delivery is at least once, with 7 attempts in about a day; the extraction page shows the state, and an owner can send a failed one again. Migration `0020` adds `extraction_deliveries`. Tests: `test_extraction_push.py` (SQLite, and Postgres as `inbox_app`, with a local receiver), `test_migrations.py`, `test_rls.py`, `test_architecture.py`, `web/tests/delivery.test.ts` and `web/e2e/extractions.spec.ts`. Not tried with a real receiver, and not in the demo.

### 2027-01-02 — 2.15: sign-in links, invoice notices and a daily digest by email

The sign-in page can ask Supabase for a link, for an existing account only, with the same answer for every address. On `/notices` each member turns on their own emails: an invoice of the plan was paid or failed (owners), and a daily digest of counts. `worker --send-notices` sends them through Resend, from an outbox, and never to a contact ([ADR 0047](../decisions/0047-member-notices.md), setup in [deploy.md](../deploy.md#email-to-members-resend)). Migration `0021` adds `notice_settings` and `notices`. Tests: `test_notices.py` (SQLite, and Postgres as `inbox_app`), `test_architecture.py`, `test_migrations.py`, `test_rls.py`, `web/tests/email-link.test.ts`, `web/tests/notices.test.ts` and `web/e2e/notices.spec.ts`. Not tried with a real Resend account, and not in the demo.

### 2027-01-02 — 2.13: approved replies go to HubSpot

An approval is queued in the same transaction and told to the customer's CRM by `worker --sync-crm`: the contact, one interaction and the open tasks, never the text ([ADR 0046](../decisions/0046-crm-sync.md), setup and hand test in [deploy.md](../deploy.md#sync-approved-replies-to-hubspot)). Existing contacts are only filled where they have no name. Finished steps are not repeated, with 7 attempts in about a day; the draft page shows the state, and an owner can try a failed one again. Migration `0022` adds `crm_syncs`. Tests: `test_crm_sync.py` (SQLite, and Postgres as `inbox_app`, with a local stand-in for HubSpot), `test_migrations.py`, `test_rls.py`, `test_architecture.py`, `web/tests/crm.test.ts` and `web/e2e/crm.spec.ts`. Not tried with a real HubSpot account, and not in the demo.

### 2027-01-02 — 2.14: invoices in a QuickBooks sandbox company

On a checked invoice's page a member confirms the values and the customer, and `worker --sync-invoices` creates the invoice in a QuickBooks Online sandbox company ([ADR 0048](../decisions/0048-quickbooks-invoices.md), setup and hand test in [deploy.md](../deploy.md#create-invoices-in-quickbooks-sandbox)). A lost answer is looked for before anything is repeated, and an ended connection uses up no attempt. `app.cli.quickbooks_auth` connects, by hand. Migration `0023` adds `invoices`. Tests: `test_invoices.py` and `test_quickbooks.py` (SQLite, and Postgres as `inbox_app`, with a stand-in for QuickBooks), `test_migrations.py`, `test_rls.py`, `test_architecture.py`, `web/tests/invoicing.test.ts` and `web/e2e/invoices.spec.ts`. Not tried with a real sandbox company, and not in the demo.
