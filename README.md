# AI Inbox & Document Assistant

An omnichannel AI inbox: email, SMS, WhatsApp and phone calls land in one place, an AI agent
classifies them, drafts replies from a knowledge base and per-contact memory, extracts data from
documents, and nothing goes out without a human approval. Built as a portfolio project with
synthetic data.

> Status: in progress. See [SPEC.md](SPEC.md) for what is done.

## Project tracking

- **Plan and history:** [`docs/`](docs/README.md): plan, architecture, per-stage dev logs, and decision records.
- **Tasks:** every [`SPEC.md`](SPEC.md) task is a [GitHub issue](https://github.com/cindy12651269/ai-inbox-assistant/issues?q=is%3Aissue), and every PR closes one.
- **Milestones:** one per stage, with due dates: [milestones](https://github.com/cindy12651269/ai-inbox-assistant/milestones).
- **Boards:** one GitHub Project per stage (Todo / In Progress / Done): [Projects](https://github.com/cindy12651269/ai-inbox-assistant/projects).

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

### Database and demo data

```bash
cd api
export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox
alembic upgrade head
python -m app.cli.seed_demo     # 15 synthetic emails via FakeMailProvider, then triage; re-running dedups
python -m app.cli.triage        # triage any messages still `new` (seed_demo and fetch already do this)
```

New messages go through the LangGraph triage flow (classify → urgency → retrieve memory + KB →
draft → guardrail → human review) and end as **pending drafts** with a full `audit_log` trail. Pass
`--no-triage` to `seed_demo` or `fetch` to store messages only.

### LLM provider

Pick the model with environment variables (exported in your shell or injected by Docker Compose;
the code never reads `.env` itself). Each CLI prints the LLM it uses before triaging.

| `LLM_PROVIDER` | Also needs | Notes |
|---|---|---|
| `baseline`, or unset with no model setting | nothing | **Offline keyword baseline, not a model.** Keyword rules that answer in the same JSON, for the demo, tests and as the eval baseline. Its drafts and categories are not model results. |
| `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL` | Chat Completions with strict JSON-schema structured outputs. Optional `OPENAI_BASE_URL`. Set `OPENAI_INPUT_USD_PER_MTOK` and `OPENAI_OUTPUT_USD_PER_MTOK` (USD per million tokens) to record cost; without them cost is stored as unknown (null), not zero. |
| `ollama` | `OLLAMA_MODEL` | `/api/chat` with a JSON-schema `format`. `OLLAMA_BASE_URL` defaults to `http://localhost:11434`. Cost is recorded as 0 (local hardware). |

`LLM_TIMEOUT_SECONDS` (default 60) applies to both providers. A provider that is selected but
missing settings is an error; it never falls back to the baseline silently. So is `OPENAI_MODEL` or
`OLLAMA_MODEL` set without `LLM_PROVIDER`. Empty or whitespace-only values count as unset, so the
blank keys in `.env.example` give the baseline. When the provider does not report token usage, it
is stored as unknown (null), never 0. Every call writes an
`llm.call` audit row with the model the provider reports, its token counts, cost and latency. Calls
are never retried automatically (that is task 1.11), so each billed call has exactly one audit row.
Tests mock all HTTP and block real network access.

### Gmail (OAuth test mode)

1. In Google Cloud Console, enable the Gmail API, create an OAuth client of type **Desktop app**,
   keep the consent screen in **Testing** and add your own account as a test user.
2. Put `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`, then export it in your shell
   (`set -a; source .env; set +a`). The code reads the environment only, never `.env` itself.
3. `python -m app.cli.gmail_auth` opens the browser once and stores the token in
   `api/.secrets/gmail_token.json` (gitignored, mode 0600; override with `GMAIL_TOKEN_PATH`).
4. `python -m app.cli.fetch --days 7` stores new messages (dedup per org and provider), writes an
   `audit_log` row for every fetch, and triages the new messages into pending drafts.

Tests never call Google: they use `FakeMailProvider` and a stubbed Gmail service.

Built with Claude Code; every change is planned, reviewed and tested by me.
