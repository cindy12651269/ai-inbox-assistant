# AI Inbox & Document Assistant

An omnichannel AI inbox: email, SMS, WhatsApp and phone calls land in one place, an AI agent
classifies them, drafts replies from a knowledge base and per-contact memory, extracts data from
documents, and nothing goes out without a human approval. Built as a portfolio project with
synthetic data.

> Status: in progress. See [SPEC.md](SPEC.md) for what is done.

## Modules

### Inbox & human review
Classification, urgency, drafts with cited sources, guardrails, approve / edit / reject, audit log.

### Documents & invoices
OCR → structured fields with confidence → validation rules → review queue → invoice → QuickBooks sandbox.

### Voice & messaging
Twilio voice and SMS, WhatsApp Cloud API, one timeline per contact, human handoff.

### Mobile
Expo app: review drafts, push notifications, photo capture of paper documents.

### Chrome extension & fine-tuning
Approve drafts from a side panel; LoRA-tuned classifier served with Ollama.

### Evaluation
Accuracy, cost and latency per model on a fixed synthetic set (report table goes here).

## Architecture

FastAPI + LangGraph backend behind a Node.js webhook gateway; Next.js + Supabase + Stripe web app;
Postgres with pgvector. Every LLM call and state change is audited; PII is masked in logs.

## Run locally

```bash
cp .env.example .env
docker compose up
# tests
cd api && pip install -e ".[dev]" && pytest -q
```

Built with Claude Code; every change is planned, reviewed and tested by me.
