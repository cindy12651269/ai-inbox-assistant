# SPEC — AI Inbox & Document Assistant

Portfolio project. One backend, five entry points (web, mobile, voice/messaging, Chrome extension, MCP).
All data is synthetic. This file is the definition of done: every PR implements one task below and
updates its checkbox.

Synthetic data domain: a generic small-business customer-service inbox (quotes, complaints,
invoices, scheduling, other).

## Workflow

Every task has a GitHub issue (number in parentheses after each task below), a stage milestone and a card in that stage's GitHub Project.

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

## Stage 1 — Core (Gmail, AI triage, human review, documents, RAG, eval)

- [x] 1.1 Monorepo, Docker Compose (FastAPI + Postgres/pgvector), CI (ruff + pytest) (#5)
- [x] 1.2 Domain core: draft state machine, consent rules, PII masking, extraction validation (pure Python, tested) (#6)
- [x] 1.3 Gmail OAuth (test mode) behind `MailProvider`; store messages (#7)
- [x] 1.4 LangGraph flow: classify → urgency → retrieve memory + KB → draft → guardrail → human review; structured outputs (#8)
- [x] 1.5 Review API: `pending → approved | edited | rejected`; send only after approval (#9)
- [x] 1.6 PDF/scan extraction: OCR (Tesseract, vision LLM, or Azure Document Intelligence free tier) → fields with confidence → validation rules → review queue; eval compares the OCR backends (#10)
- [ ] 1.7 RAG knowledge base: pgvector + Postgres full-text (hybrid), cited sources (#11)
- [ ] 1.8 Long-term contact memory: preferences, past decisions, human corrections; view/edit/delete; source per memory (#12)
- [ ] 1.9 Slack webhook for urgent items and extracted tasks (#13)
- [ ] 1.10 Eval set (30–50 emails, 10–20 PDFs, gold answers); one command reports accuracy, cost, latency per model (#14)
- [ ] 1.11 Retries on timeout / invalid JSON; fall back to human (#15)

Acceptance: a new email reaches "pending draft" automatically with a full audit trail; eval report renders as a table.

## Stage 2 — SaaS

- [ ] 2.1 Next.js (App Router) + shadcn/ui: inbox, detail, review, extraction results, KB upload, audit log (#16)
- [ ] 2.2 Supabase Auth; `org_id` + RLS on every table (#17)
- [ ] 2.3 Stripe test mode: Free/Pro checkout, portal, webhooks, monthly usage cap (#18)
- [ ] 2.4 Usage dashboard: messages, LLM cost, eval accuracy (#19)
- [ ] 2.5 Background queue: intake keeps working when the LLM is down; backlog processed after recovery (#20)
- [ ] 2.6 LangGraph checkpoints in Postgres: resume after human review; cache step results, rerun only changed steps (#21)
- [ ] 2.7 Outlook (Microsoft Graph) and IMAP/SMTP providers; form webhook intake; dedup (#22)
- [ ] 2.8 CSV contact import with column mapping and preview (#23)
- [ ] 2.9 Consent & send rules enforced at the send layer (per channel, opt-out, quiet hours, frequency) (#24)
- [ ] 2.10 Push validated extractions to an external webhook (#25)
- [ ] 2.11 Automation controls: global pause, per-contact pause, opt-out (#26)
- [ ] 2.12 LLM provider switch: OpenAI / Claude / Ollama (Azure OpenAI optional: needs pay-as-you-go, trial quota is 0) (#27)
- [ ] 2.13 HubSpot CRM sync behind `CRMProvider` (#28)
- [ ] 2.14 Invoices from extractions → QuickBooks Online sandbox (OAuth2) (#29)
- [ ] 2.15 Transactional email via Resend (magic link, invoice notice, daily digest) (#30)
- [ ] 2.16 Node.js gateway (TypeScript + Express): verify webhook signatures, forward to FastAPI (#31)
- [ ] 2.17 MCP server (TypeScript): `search_inbox`, `get_draft`, `approve_draft`, `query_knowledge_base` (#32)
- [ ] 2.18 AWS Terraform template in `infra/` (not applied) (#33)
- [ ] 2.18b Azure: Microsoft Entra ID app registration for Outlook; "Sign in with Microsoft" via Supabase Azure provider; Azure template (Container Apps + Azure Database for PostgreSQL) in `infra/` (not applied) (#34)
- [ ] 2.19 Deploy: Vercel + Render free tier + Supabase; demo account with preloaded data (#35)
- [ ] 2.20 README showcase and demo video: feature overview with screenshots, one README section per feature with stable anchors, chaptered demo script with timestamps; no secrets, synthetic data only (#73)

## Stage 3 — Voice, SMS, WhatsApp

- [ ] 3.1 Voice agent on free credits (Vapi or Retell) or Twilio trial; OpenAI Realtime optional, only with a spending cap; tools: KB search, create task, human handoff (#36)
- [ ] 3.2 Call summary + transcript → inbox review flow (#37)
- [ ] 3.3 Twilio two-way SMS (trial, verified numbers); STOP opts out everywhere (#38)
- [ ] 3.4 WhatsApp Cloud API (test number); same memory, KB and review flow (#39)
- [ ] 3.5 One timeline per contact across email, SMS, WhatsApp, calls (#40)
- [ ] 3.6 Optional: second voice path (the option not used in 3.1), compared in the README (#41)

## Stage 4 — Mobile (Expo)

- [ ] 4.1 Inbox, detail, review, call log, push notifications, photo capture → OCR (#42)
- [ ] 4.2 Android APK via EAS free tier on GitHub Releases (#43)
- [ ] 4.3 Store-ready: icons, IDs, privacy policy, in-app account deletion, production profiles, store assets (#44)

## Stage 5 — Chrome extension & fine-tuning

- [ ] 5.1 Manifest V3 side panel: pending drafts, approve/edit (#45)
- [ ] 5.2 User-triggered `captureVisibleTab` → vision LLM summary → task (#46)
- [ ] 5.3 LoRA fine-tune of a small open model for classification (Colab), served via Ollama, compared in the eval report (#47)

## Out of scope

Real phone numbers, app-store publishing, AWS apply, ERP / industry systems, real customer data.
