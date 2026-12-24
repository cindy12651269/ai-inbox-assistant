# SPEC — AI Inbox & Document Assistant

Portfolio project. One backend, five entry points (web, mobile, voice/messaging, Chrome extension, MCP).
All data is synthetic. This file is the definition of done: every PR implements one task below and
updates its checkbox.

Synthetic data domain: a generic small-business customer-service inbox (quotes, complaints,
invoices, scheduling, other).

## Workflow

Every task has a GitHub issue (number in parentheses after each task below), the `v1` or `v2` milestone and a card in its stage's GitHub Project. v1 tasks are also on the v1 board.

1. Start from the task's issue and move it to **In Progress**.
2. Branch `task/<id>-<slug>` (e.g. `task/1.4-langgraph-flow`); the PR body includes `Closes #<issue>`.
3. In the same PR: tick the box below, update `docs/stages/stage-N-*.md` (task table and dev log entry), and add an ADR in `docs/decisions/` when a design decision is made.
4. Low-severity review findings for a task go into **one** `type:follow-up` issue for that task, titled `[<task id> follow-up] <theme>`, as a checklist (one line per finding: the problem and the intended fix). If that issue already exists, add the new items to it instead of opening another. They never go in the PR as a list.

## Non-negotiables

- Nothing is sent to a customer without a recorded human approval (or an explicit, audited auto-send rule).
- Every LLM call and every state change writes an `audit_log` row (model, tokens, cost, latency, actor).
- PII (email, phone, ID numbers) is masked in logs and audit payloads.
- Every channel respects per-channel consent, cross-channel opt-out, quiet hours and frequency limits.
- No secrets in git. No real customer data.

## v1 — Core release

The current goal. v1 is done only when all five are true:

1. **Email flow works end to end:** message in → AI classifies → draft from the knowledge base with cited passages → human approves, edits or rejects → audit log entry. Preloaded synthetic attachments show their extracted fields for review; there are no public uploads. No SMS, WhatsApp, phone, mobile app or Chrome extension.
2. **A real evaluation table:** 40–60 cases across email classification, retrieval and citations, and document field extraction, with per-category accuracy, and a comparison of full-text, vector and hybrid (full-text + vector, Postgres FTS) retrieval. Every number comes from an actual run.
3. **CI regression gates** fail the build when scores drop below thresholds taken from the first real baseline run.
4. **A live demo** on a free or low-cost host with synthetic data: submit an email, see the cited draft, approve or reject it. Rate limit, daily cap, API key only as a host environment variable; free-tier limits such as cold starts are stated.
5. **The README is a case study:** Problem → Approach → Result with the real metrics, setup steps and a demo walkthrough, without "Status: in progress".

Order: 2.21 (#83) → 2.19 (#35) → 1.10 (#14) → 2.22 (#84) → 2.20 (#73). The follow-ups #71 and #79 are done with the tasks that need them.

Every other open task below is marked **v2**: deferred, not dropped.

## Stage 1 — Core (Gmail, AI triage, human review, documents, RAG, eval)

- [x] 1.1 Monorepo, Docker Compose (FastAPI + Postgres/pgvector), CI (ruff + pytest) (#5)
- [x] 1.2 Domain core: draft state machine, consent rules, PII masking, extraction validation (pure Python, tested) (#6)
- [x] 1.3 Gmail OAuth (test mode) behind `MailProvider`; store messages (#7)
- [x] 1.4 LangGraph flow: classify → urgency → retrieve memory + KB → draft → guardrail → human review; structured outputs (#8)
- [x] 1.5 Review API: `pending → approved | edited | rejected`; send only after approval (#9)
- [x] 1.6 PDF/scan extraction: OCR (Tesseract, vision LLM, or Azure Document Intelligence free tier) → fields with confidence → validation rules → review queue; eval compares the OCR backends (#10)
- [x] 1.7 RAG knowledge base: pgvector + Postgres full-text (hybrid), cited sources (#11)
- [x] 1.8 Long-term contact memory: preferences, past decisions, human corrections; view/edit/delete; source per memory (#12)
- [x] 1.9 Slack webhook for urgent items and extracted tasks (#13) · **v2**
- [x] 1.10 v1 evaluation: 40–60 synthetic cases (classification, retrieval, documents), per-category accuracy, cost and latency; full-text vs vector vs hybrid; comparing embedding models is v2 (#14)
- [x] 1.11 Retries on timeout / invalid JSON; fall back to human (#15)

Acceptance: a new email reaches "pending draft" automatically with a full audit trail; eval report renders as a table.

## Stage 2 — SaaS

- [ ] 2.1 Next.js (App Router) + shadcn/ui: inbox, detail, review, extraction results, KB upload, audit log (#16) · **v2**
- [x] 2.2 Supabase Auth; `org_id` + RLS on every table (#17) · **v2**
- [ ] 2.3 Stripe test mode: Free/Pro checkout, portal, webhooks, monthly usage cap (#18) · **v2**
- [ ] 2.4 Usage dashboard: messages, LLM cost, eval accuracy (#19) · **v2**
- [ ] 2.5 Background queue: intake keeps working when the LLM is down; backlog processed after recovery (#20) · **v2**
- [ ] 2.6 LangGraph checkpoints in Postgres: resume after human review; cache step results, rerun only changed steps (#21) · **v2**
- [ ] 2.7 Outlook (Microsoft Graph) and IMAP/SMTP providers; form webhook intake; dedup (#22) · **v2**
- [ ] 2.8 CSV contact import with column mapping and preview (#23) · **v2**
- [ ] 2.9 Consent & send rules enforced at the send layer (per channel, opt-out, quiet hours, frequency) (#24) · **v2**
- [ ] 2.10 Push validated extractions to an external webhook (#25) · **v2**
- [ ] 2.11 Automation controls: global pause, per-contact pause, opt-out (#26) · **v2**
- [ ] 2.12 LLM provider switch: OpenAI / Claude / Ollama (Azure OpenAI optional: needs pay-as-you-go, trial quota is 0) (#27) · **v2**
- [ ] 2.13 HubSpot CRM sync behind `CRMProvider` (#28) · **v2**
- [ ] 2.14 Invoices from extractions → QuickBooks Online sandbox (OAuth2) (#29) · **v2**
- [ ] 2.15 Transactional email via Resend (magic link, invoice notice, daily digest) (#30) · **v2**
- [ ] 2.16 Node.js gateway (TypeScript + Express): verify webhook signatures, forward to FastAPI (#31) · **v2**
- [ ] 2.17 MCP server (TypeScript): `search_inbox`, `get_draft`, `approve_draft`, `query_knowledge_base` (#32) · **v2**
- [ ] 2.18 AWS Terraform template in `infra/` (not applied) (#33) · **v2**
- [ ] 2.18b Azure: Microsoft Entra ID app registration for Outlook; "Sign in with Microsoft" via Supabase Azure provider; Azure template (Container Apps + Azure Database for PostgreSQL) in `infra/` (not applied) (#34) · **v2**
- [x] 2.19 Deploy the public demo: Render or similar, free Postgres with pgvector (Neon or Supabase), synthetic seed data (#35)
- [x] 2.20 README case study and demo walkthrough: Problem → Approach → Result, measured numbers only, setup steps (#73)
- [x] 2.21 Public demo app: submit an email, see the cited draft, approve, edit or reject it; extracted fields of preloaded attachments; rate limit, daily cap, data expiry; nothing is sent (#83)
- [x] 2.22 CI regression gates on evaluation scores (#84)

## Stage 3 — Voice, SMS, WhatsApp

- [ ] 3.1 Voice agent on free credits (Vapi or Retell) or Twilio trial; OpenAI Realtime optional, only with a spending cap; tools: KB search, create task, human handoff (#36) · **v2**
- [ ] 3.2 Call summary + transcript → inbox review flow (#37) · **v2**
- [ ] 3.3 Twilio two-way SMS (trial, verified numbers); STOP opts out everywhere (#38) · **v2**
- [ ] 3.4 WhatsApp Cloud API (test number); same memory, KB and review flow (#39) · **v2**
- [ ] 3.5 One timeline per contact across email, SMS, WhatsApp, calls (#40) · **v2**
- [ ] 3.6 Optional: second voice path (the option not used in 3.1), compared in the README (#41) · **v2**

## Stage 4 — Mobile (Expo)

- [ ] 4.1 Inbox, detail, review, call log, push notifications, photo capture → OCR (#42) · **v2**
- [ ] 4.2 Android APK via EAS free tier on GitHub Releases (#43) · **v2**
- [ ] 4.3 Store-ready: icons, IDs, privacy policy, in-app account deletion, production profiles, store assets (#44) · **v2**

## Stage 5 — Chrome extension & fine-tuning

- [ ] 5.1 Manifest V3 side panel: pending drafts, approve/edit (#45) · **v2**
- [ ] 5.2 User-triggered `captureVisibleTab` → vision LLM summary → task (#46) · **v2**
- [ ] 5.3 LoRA fine-tune of a small open model for classification (Colab), served via Ollama, compared in the eval report (#47) · **v2**

## Stage 6 — Security

Security review and hardening, the last stage, under its own milestone.

- [ ] 6.1 Threat model: assets, actors, data flows, trust boundaries, accepted risks (#134)
- [ ] 6.2 AI attack tests: prompt injection and data leakage, in CI without a paid model call (#135)
- [ ] 6.3 CI security scans: dependencies, secrets, static analysis (#136)
- [ ] 6.4 Access control and API review: who may call every endpoint and job, input and rate limits (#137)
- [ ] 6.5 Secrets management and rotation: inventory, rotation steps, least access (#138)
- [ ] 6.6 Detection and incident response: alerts, runbook, tabletop exercise (#139)

## Out of scope

Real phone numbers, app-store publishing, AWS apply, ERP / industry systems, real customer data.
