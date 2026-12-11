# Stage 2 — SaaS

**Milestone:** [Stage 2 SaaS](https://github.com/cindy12651269/ai-inbox-assistant/milestone/2) · **Project:** Stage 2 — SaaS: Web App, Multi-tenancy, Billing, Integrations, Deploy

## Goal

Turn the backend into a product people can sign up for, pay for and share across tenants, and deploy a live demo.

**Acceptance:** a new user signs up, upgrades to Pro with a Stripe test card and sees the cap change; two test orgs can't see each other's data (automated test); the demo account works without connecting Gmail (preloaded data).

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 2.1 Next.js + shadcn/ui: inbox, detail, review, extractions, KB upload, audit log | #16 | | Todo |
| 2.2 Supabase Auth; org_id + RLS on every table | #17 | | Todo |
| 2.3 Stripe test mode: Free/Pro checkout, portal, webhooks, monthly usage cap | #18 | | Todo |
| 2.4 Usage dashboard: messages, LLM cost, eval accuracy | #19 | | Todo |
| 2.5 Background queue: intake survives LLM outage, backlog processed on recovery | #20 | | Todo |
| 2.6 LangGraph checkpoints in Postgres: resume after review, cache step results | #21 | | Todo |
| 2.7 Outlook (Graph) and IMAP/SMTP providers; form webhook intake; dedup | #22 | | Todo |
| 2.8 CSV contact import with column mapping and preview | #23 | | Todo |
| 2.9 Consent & send rules enforced at the send layer | #24 | | Todo |
| 2.10 Push validated extractions to an external webhook | #25 | | Todo |
| 2.11 Automation controls: global pause, per-contact pause, opt-out | #26 | | Todo |
| 2.12 LLM provider switch: OpenAI / Claude / Ollama | #27 | | Todo |
| 2.13 HubSpot CRM sync behind CRMProvider | #28 | | Todo |
| 2.14 Invoices from extractions → QuickBooks Online sandbox | #29 | | Todo |
| 2.15 Transactional email via Resend: magic link, invoice notice, daily digest | #30 | | Todo |
| 2.16 Node.js gateway (TypeScript + Express): verify webhook signatures, forward to FastAPI | #31 | | Todo |
| 2.17 MCP server (TypeScript): search_inbox, get_draft, approve_draft, query_knowledge_base | #32 | | Todo |
| 2.18 AWS Terraform template in infra/ (not applied) | #33 | | Todo |
| 2.18b Azure: Entra ID app for Outlook, Sign in with Microsoft, Azure template (not applied) | #34 | | Todo |
| 2.19 Deploy: Vercel + Render + Supabase; demo account with preloaded data | #35 | | Todo |
| 2.20 README showcase and demo video | #73 | | Todo |

## Recommended order

1. 2.1 Web app (#16)
2. 2.2 Auth and multi-tenancy (#17)
3. 2.3 Billing (#18)
4. 2.19 Deploy (#35)

These come first so that a deployable demo exists early. Then 2.20 (#73), followed by the remaining Stage 2 tasks. These issues carry the `priority:demo-first` label, as does the Tesseract title-line item in #71.

The KB upload page in 2.1 depends on 1.7 (#11).

## Out of scope

- Applying the AWS or Azure templates (templates only, no running infrastructure).

## Dev log

Each task PR adds an entry here: what shipped, key decisions, review findings and fixes, test count, how to verify.

### 2026-12-11 — Planning: demo-first order

Added the recommended order and task 2.20 (#73). No code changes.
