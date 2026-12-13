# Plan

## Goal

Build a complete AI inbox and document assistant as a SaaS product. Email, SMS, WhatsApp and phone calls land in one inbox. An AI agent classifies each message, drafts a reply from a knowledge base and per-contact memory, and extracts structured data from documents. Nothing is sent without human approval.

The emphasis is **AI reliability**, not just features:

- an evaluation set with gold answers for classification and extraction accuracy
- cost, tokens and latency recorded for every LLM call
- retries and a fallback to a human when the model fails
- a full audit trail with PII masked

Target use cases: AI inbox and customer-service automation; document extraction (claims, recruiting, invoices); SaaS MVPs with AI features; adding voice or mobile AI to an existing system.

## Definition of done

**v1 (current):** the five criteria at the top of [`SPEC.md`](../SPEC.md): the email flow end to end, a real evaluation table, CI regression gates, a live demo and a README case study.

**v2 (deferred):** the rest of the stages below, including SaaS breadth, voice and messaging, mobile, the extension and fine-tuning, with a 30–60 second GIF or video for each.

Throughout: a public GitHub monorepo with synthetic data only, and no real customer data anywhere.

## Architecture in one sentence

Five entry points (web, mobile, voice/messaging, Chrome extension, MCP) share one FastAPI + LangGraph backend that holds all business logic, review state and audit records. Each new entry point only calls the API. See [architecture.md](architecture.md).

## Stages

Open tasks are in the `v1` or `v2` [GitHub milestone](https://github.com/cindy12651269/ai-inbox-assistant/milestones), without due dates. Tasks and their status live in [`SPEC.md`](../SPEC.md) and the stage files.

| Stage | Goal | Acceptance |
|---|---|---|
| [1 — Core](stages/stage-1-core.md) | Gmail intake → AI classification and drafts → human review → send; PDF extraction; RAG; contact memory; eval | A new email reaches "pending draft" automatically with a full audit trail; the eval report renders as a table; tests cover the review state machine and the extraction schema |
| [2 — SaaS](stages/stage-2-saas.md) | Turn the backend into a product people can sign up for, pay for and share across tenants; deploy the demo | A new user signs up, upgrades to Pro with a Stripe test card and sees the cap change; two test orgs can't see each other's data (automated test); the demo account works without connecting Gmail |
| [3 — Voice, SMS & WhatsApp](stages/stage-3-voice-messaging.md) | A voice agent on a real phone system, connected to the same RAG, tasks and review flow; SMS and WhatsApp channels | A recorded real call covers Q&A, handoff and summary; the README diagram shows the voice provider and the backend; one contact's email, SMS, WhatsApp and calls form one timeline |
| [4 — Mobile](stages/stage-4-mobile.md) | Review AI drafts on the phone; installable without a store | The APK installs and signs in to the demo account; approving on the phone updates the web app; urgent mail triggers a push; the production build succeeds and store assets are complete |
| [5 — Extension & fine-tuning](stages/stage-5-extension-ml.md) | Browser side panel, user-triggered screen capture, a custom fine-tuned classifier | Approving in the extension updates the web app; a capture creates a summary task; the eval report gains a fine-tuned model column |

### Stage 1 scope
- Monorepo, Docker Compose (FastAPI + Postgres/pgvector), CI.
- Gmail OAuth in Google Cloud test mode, behind a `MailProvider` interface so Outlook and IMAP can follow in Stage 2.
- LangGraph flow: classify (quote, complaint, invoice, scheduling, other) → urgency → retrieve memory and KB → draft → guardrail → human review, with Pydantic structured outputs. The guardrail blocks auto-send when a draft contains commitments, amounts or sensitive data.
- Review API: `pending → approved | edited | rejected`; send only after approval.
- Document extraction: invoices and quotes → fields (vendor, amount, date, line items) with confidence. Scans go through OCR (Tesseract, a vision LLM or Azure Document Intelligence free tier), and the eval compares the three. Validation rules send failures to a human queue.
- RAG: pgvector plus Postgres full-text (hybrid), cited sources, model comparison on accuracy and cost.
- Long-term contact memory: preferences, past decisions, human corrections; view, edit, delete; source per memory.
- Slack webhook for urgent items and extracted tasks.
- Eval set: 40–60 synthetic cases with gold answers (classification, retrieval and citations, document fields); one command reports per-category accuracy, cost and latency per model, and compares full-text, vector and hybrid retrieval.
- Retries on timeout or invalid JSON, then fall back to a human.
- PII masking in logs and audit records.

### Stage 2 scope
- Next.js (App Router) + Tailwind + shadcn/ui: inbox, detail, review, extraction results, KB upload, audit log.
- Supabase Auth; `org_id` and Row Level Security on every table.
- Stripe test mode: Free/Pro, Checkout, Customer Portal, webhooks, monthly usage cap. Usage dashboard.
- Background queue so intake survives an LLM outage; LangGraph checkpoints in Postgres with step caching.
- Outlook (Microsoft Graph) and IMAP/SMTP providers, form webhook intake, dedup. CSV contact import.
- Consent and send rules at the send layer; automation controls (global pause, per-contact pause, opt-out).
- LLM provider switch (OpenAI / Claude / Ollama), so the stack can be fully self-hosted.
- Integrations: outbound extraction webhook, HubSpot behind `CRMProvider`, QuickBooks Online sandbox invoices, Resend transactional email.
- Node.js (TypeScript + Express) gateway that verifies webhook signatures; TypeScript MCP server with `search_inbox`, `get_draft`, `approve_draft`, `query_knowledge_base`.
- AWS (ECS Fargate + RDS) and Azure (Container Apps + Azure Database for PostgreSQL) templates, not applied. Microsoft Entra ID app registration and "Sign in with Microsoft".
- Deploy: the v1 demo page on Render or similar with free Postgres (Neon or Supabase) and synthetic data; the Next.js app follows in v2.

### Stage 3 scope
- Voice agent on free credits (Vapi or Retell) or the Twilio trial; OpenAI Realtime optional, only with a spending cap ([ADR 0011](decisions/0011-voice-provider-order.md)). Tools `search_knowledge_base`, `create_task`, `request_human_handoff`; tool calls, duration and cost audited.
- Transcript → summary and tasks → a new inbox item in the review flow.
- Two-way SMS (verified numbers); STOP opts out on every channel. WhatsApp Cloud API test number with the same memory, KB and review flow.
- One timeline per contact. Optional second voice path for comparison.
- Fallback if the Twilio trial expires: a hosted platform's web call, same flow.

### Stage 4 scope
- Expo (React Native + TypeScript + Expo Router), Supabase Auth with the same accounts.
- Inbox by urgency, detail, review, call log, push notifications, camera capture into the OCR flow.
- Android APK via EAS free tier on GitHub Releases; Expo Go for iPhone.
- Store-ready: icons, IDs, privacy policy, in-app account deletion, production profiles, store assets, publishing steps in the README.

### Stage 5 scope
- Manifest V3 side panel with pending drafts and approve/edit.
- User-triggered `captureVisibleTab` → vision LLM summary → task. Never automatic.
- LoRA fine-tune of a small open model for classification on Colab, served via Ollama, compared in the eval report.

## Out of scope

Overall: real phone numbers, app-store publishing, applying the AWS or Azure templates, ERP and industry-specific systems, real customer data.

| Stage | Not doing |
|---|---|
| 1 | Web UI, auth and multi-tenancy (Stage 2); Outlook and IMAP (Stage 2) |
| 2 | Applying cloud templates; Azure OpenAI is optional (its trial quota is 0) |
| 3 | Upgrading Twilio to paid, buying numbers, publishing a number for customers, outbound calls |
| 4 | Publishing to the App Store or Google Play |
| 5 | Publishing to the Chrome Web Store |

New ideas outside these stages go into the README roadmap, not into the current stage.

## Way of working

- `SPEC.md` holds every task and its acceptance criteria. `CLAUDE.md` holds commands, conventions and gotchas, and stays short.
- One task per PR. Plan first, then implement with tests. A Stop hook runs `scripts/check.sh` before work counts as done. A read-only reviewer checks the diff against `SPEC.md` for correctness gaps. CI must be green before merge.
- Development is AI-assisted (Claude Code). Every change is planned, reviewed and tested by the author.
