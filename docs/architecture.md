# Architecture

Five entry points, one backend, a set of external services. Business logic, review state and audit records live only in the FastAPI backend; every entry point is a client of its API.

```mermaid
flowchart LR
    subgraph Entry["Entry points"]
        WEB["Web app<br/>Next.js + shadcn/ui"]
        MOB["Mobile<br/>Expo"]
        EXT["Chrome extension<br/>Manifest V3"]
        MCP["MCP server<br/>TypeScript"]
        VOICE["Voice / SMS / WhatsApp<br/>Vapi, Twilio, WhatsApp Cloud API"]
    end

    GW["Webhook gateway<br/>Node.js + Express<br/>signature checks"]

    subgraph Backend["FastAPI backend (api/)"]
        API["REST + WebSocket API"]
        FLOW["LangGraph flow<br/>classify → urgency → retrieve → draft → guardrail → review"]
        SEND["Send layer<br/>approval + consent checks"]
        DOM["Domain core<br/>pure rules, no I/O"]
        AUD["Audit writer<br/>PII masking"]
    end

    DB[("Postgres + pgvector")]

    subgraph Ext["External services"]
        LLM["LLM providers<br/>OpenAI, Claude, Ollama, Realtime"]
        MAIL["Mailboxes<br/>Gmail, Outlook, IMAP"]
        SAAS["Supabase Auth, Stripe, Resend"]
        INT["HubSpot, QuickBooks, Slack,<br/>outbound webhooks"]
    end

    WEB --> API
    MOB --> API
    EXT --> API
    MCP --> API
    VOICE --> GW --> API
    API --> FLOW --> DOM
    FLOW --> LLM
    FLOW --> SEND
    SEND --> MAIL
    API --> MAIL
    API --> SAAS
    SEND --> INT
    FLOW --> AUD
    SEND --> AUD
    API --> DB
    AUD --> DB
```

Status: the domain core, Gmail and fake mail providers, ingestion, the audit writer and the LangGraph triage flow (OpenAI or Ollama via `LLM_PROVIDER`, an offline keyword baseline when none is set, a hybrid-search knowledge base, and a stub for contact memory) exist today (Stage 1, tasks 1.1–1.4). Everything else in the diagram is planned; see [`SPEC.md`](../SPEC.md).

## Rules the architecture enforces

- **One send path.** Only the send layer may call a provider's `send()`. It checks draft approval and consent first, and consent again right before the call. A pause of the org or the contact is checked at both points, before every other rule ([ADR 0039](decisions/0039-automation-controls.md)). In quiet hours or at the frequency limit it queues the reviewer's request, which the worker sends later through the same path ([ADR 0035](decisions/0035-consent-and-send-rules.md)). `api/tests/test_architecture.py` fails on any other way out: an alias of `.send`, a network library or SDK in the wrong file, an adapter used directly.
- **Another way out for data: the extraction webhook.** `app/push/` posts checked extractions to the one address in the settings. It cannot read messages, drafts or contacts, and a pause does not stop it ([ADR 0042](decisions/0042-extraction-webhook.md)).
- **And the CRM sync.** `app/crm/` tells the customer's CRM of approved replies: address, name, one interaction and open tasks, never the text. It cannot send or approve, and a pause does not stop it ([ADR 0046](decisions/0046-crm-sync.md)).
- **And invoices that a person confirmed.** `app/accounting/` creates them in the org's own accounting program, a QuickBooks sandbox company. It cannot send mail or read messages, and a pause does not stop it ([ADR 0048](decisions/0048-quickbooks-invoices.md)).
- **Emails to our own members are a path of their own.** `app/notices/` sends counts and fixed sentences through Resend, only to members who turned them on. It cannot read messages or contacts, the reply path does not use it, and a pause does not stop it ([ADR 0047](decisions/0047-member-notices.md)).
- **A caller reaches three tools only.** The voice agent can search the knowledge base, add a task and ask for a callback. Its path cannot read messages or contacts, or send or approve ([ADR 0049](decisions/0049-voice-agent.md)).
- **Pure domain.** Business rules live in `api/app/domain/` with no I/O and are unit-tested in isolation.
- **Audit everything.** Every LLM call and state change writes an `audit_log` row. Free-text payloads are PII-masked; internal ids go in typed refs ([ADR 0002](decisions/0002-typed-audit-refs-and-pii-masking.md)).
- **Validated model output.** Every LLM response is parsed into a Pydantic schema before the flow uses it; invalid output ends the run at `needs_human`, before the draft step. The guardrail stores flags on each draft, and any flag rules out auto-send ([ADR 0005](decisions/0005-triage-flow.md)).
- **Mailboxes behind an interface.** Gmail, Outlook and IMAP all implement `MailProvider` ([ADR 0001](decisions/0001-mail-provider-interface.md)).

## Monorepo layout

```
ai-inbox-assistant/
├── api/          FastAPI + LangGraph, eval scripts, pytest
│   ├── app/domain/    pure business rules (drafts, consent, PII, extraction, ids, mail protocol,
│   │                  triage schemas, guardrail)
│   ├── app/db/        SQLAlchemy models, session, audit writer
│   ├── app/mail/      Gmail and fake providers, synthetic fixtures
│   ├── app/flow/      LangGraph triage graph, prompts, state
│   ├── app/llm/       `LLMProvider` protocol, OpenAI and Ollama providers, offline keyword baseline
│   ├── app/retrieval/ hybrid KB search (1.7); contact-memory stub until 1.8
│   ├── app/ocr/       Tesseract, vision LLM and fake `OcrBackend`s
│   ├── app/push/      validated extractions to the customer's webhook
│   ├── app/accounting/ confirmed invoices to a QuickBooks sandbox company
│   ├── app/crm/       approved replies to the customer's CRM: HubSpot, and a fake
│   ├── app/voice/     what voice platforms send, as our own types: Vapi
│   ├── app/fixtures/  synthetic PDFs and their gold answers
│   ├── app/services/  ingestion, triage, documents, extraction, draft and extraction review
│   ├── app/cli/       gmail_auth, fetch, seed_demo, triage, extract, make_documents
│   └── migrations/    Alembic
├── web/          Next.js + Supabase Auth + Stripe
├── gateway/      Node.js (TypeScript + Express) webhook gateway
├── mcp/          MCP server (TypeScript)
├── voice/        the voice assistant's configuration
├── mobile/       Expo (React Native)
├── extension/    Chrome extension (Manifest V3)
├── ml/           LoRA fine-tuning notebook
├── evals/        synthetic emails, PDFs and gold answers
├── infra/        AWS and Azure templates (not applied)
├── docs/         plan, architecture, stage logs, decisions
└── docker-compose.yml
```

## Core tables

| Table | Contents | Status |
|---|---|---|
| `messages` | Emails and call summaries: org, provider, provider id, thread, sender, subject, body, received time, source (`email` / `voice`), `triage_status` (`new` / `processing` / `drafted` / `needs_human`) and `triage_claimed_at` (when a run claimed it; [ADR 0006](decisions/0006-triage-hardening.md)). Unique per `(org_id, provider, provider_id)` | Implemented (1.3, 1.4) |
| `audit_log` | Actor, action, entity, model, tokens, cost, latency, payload (masked) + refs, timestamp | Implemented (1.3) |
| `contacts` | Who may be contacted: email, time zone, consent per channel, what was taken back, opt-out, a pause, and from a CSV import name, phone and last interaction ([ADR 0036](decisions/0036-csv-contact-import.md)). Unique per `(org_id, email)` | Implemented (1.5, 2.8, 2.11) |
| `send_workers` | When a worker that sends queued replies was last seen, one row per org ([ADR 0035](decisions/0035-consent-and-send-rules.md)) | Implemented (#186) |
| `org_automation` | Whether an org has paused all sending, by whom, when, and a version. No row: never paused ([ADR 0039](decisions/0039-automation-controls.md)) | Implemented (2.11) |
| `orgs` / `members` | Tenants and members; every table carries `org_id` with RLS | Planned (2.2) |
| `drafts` | AI drafts (one per message): status, body, category, urgency, cited passages, guardrail flags and reasons, auto-send eligibility, model, reviewer | Created in 1.4; review in 1.5 |
| `documents` | Stored PDF, PNG and JPEG files. Unique per `(org_id, sha256)` ([ADR 0008](decisions/0008-document-storage-and-ocr.md)) | Implemented (1.6a) |
| `message_attachments` | Which message carried which document, and its file name | Implemented (1.6a) |
| `extractions` | One per document: type, fields with confidence and page, issues, status (`validated` / `needs_review` / `approved` / `corrected` / `rejected`), version, reviewer ([ADR 0009](decisions/0009-extraction-review.md)) | Implemented (1.6a) |
| `extraction_deliveries` | Extraction versions on their way to the customer's webhook: state, attempts and times, no values ([ADR 0042](decisions/0042-extraction-webhook.md)) | Implemented (2.10) |
| `crm_syncs` | Approved drafts on their way to the customer's CRM: state, attempts, times and the CRM's ids, no customer data ([ADR 0046](decisions/0046-crm-sync.md)) | Implemented (2.13) |
| `invoices` | Invoices that a person confirmed: the confirmed values, state, attempts and the accounting program's ids, one per extraction ([ADR 0048](decisions/0048-quickbooks-invoices.md)) | Implemented (2.14) |
| `notice_settings` | Which emails a member turned on for themselves, and their address while any is on ([ADR 0047](decisions/0047-member-notices.md)) | Implemented (2.15) |
| `notices` | Emails to members on their way: type, state, attempts and times, no address and no text | Implemented (2.15) |
| `kb_documents` | Knowledge base files, one per org and name ([ADR 0014](decisions/0014-knowledge-base-storage.md)) | Implemented (1.7) |
| `kb_chunks` | Masked passages with embeddings (pgvector) and the model that made them | Implemented (1.7), searched with full-text and vectors |
| `memories` | Per-contact long-term memory: preferences, past decisions, human corrections, with source | Planned (1.8) |
| `tasks` | To-dos and callback requests | Planned (1.9) |
| `usage` | Monthly usage for Stripe limits | Planned (2.3) |
| `invoices` | Invoices from extractions and QuickBooks sync status | Planned (2.14) |
| `demo_sessions`, `demo_usage` | Public demo visitors and rate limits ([ADR 0015](decisions/0015-public-demo.md)) | Implemented (2.21) |
