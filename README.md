# AI Inbox & Document Assistant

An omnichannel AI inbox: email, SMS, WhatsApp and phone calls land in one place, an AI agent
classifies them, drafts replies from a knowledge base and per-contact memory, extracts data from
documents, and nothing goes out without a human approval. Built as a portfolio project with
synthetic data.

> Status: in progress. See [SPEC.md](SPEC.md) for what is done.

## Project tracking

- **Plan and history:** [`docs/`](docs/README.md): plan, architecture, per-stage dev logs, and decision records.
- **Tasks:** every [`SPEC.md`](SPEC.md) task is a [GitHub issue](https://github.com/cindy12651269/ai-inbox-assistant/issues?q=is%3Aissue), and every PR closes one.
- **Milestones:** `v1` (portfolio-ready) and `v2` (later): [milestones](https://github.com/cindy12651269/ai-inbox-assistant/milestones).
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

### Review and send (task 1.5)

The review API lists pending drafts, shows each one with its email, guardrail flags and cited
passages, and approves, edits or rejects them. **Approval never sends.** Only
`POST /drafts/{id}/send` does, after it checks consent. See
[ADR 0007](docs/decisions/0007-review-api-and-send-layer.md).

```bash
cd api
export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox
export DEV_REVIEWER_HEADER_ENABLED=true   # dev-only identity, temporary until task 2.2
export MAIL_PROVIDER=fake                 # default; `gmail` sends for real (needs gmail.send)
uvicorn app.main:app --reload

H='-H X-Dev-Reviewer:ana -H X-Dev-Org:demo -H Content-Type:application/json'
curl $H 'localhost:8000/drafts?status=pending'
curl $H localhost:8000/drafts/<id>
curl $H -X POST localhost:8000/drafts/<id>/approve -d '{"expected_version": 1, "acknowledged_flags": ["restricted_category"]}'
curl $H -X POST localhost:8000/drafts/<id>/send -d '{"expected_version": 2}'
```

| Setting | Default | Meaning |
|---|---|---|
| `DEV_REVIEWER_HEADER_ENABLED` | unset (off) | Accept `X-Dev-Reviewer` / `X-Dev-Org`. Anything but `true` means 401 on every endpoint, and so does `APP_ENV=production`. |
| `APP_ENV` | `development` | `production` disables the dev identity whatever the flag says. |
| `MAIL_PROVIDER` | `fake` | `fake` keeps sends in memory; `gmail` sends through the Gmail API. |
| `SEND_LEASE_SECONDS` | 600 | After this long, a `sending` draft may be reconciled, and a `send_unknown` one resolved as not sent. |

**What the send endpoint returns:**
- 200: sent.
- 202: deferred (quiet hours or frequency limit; send again after `retry_at`).
- 409: blocked (no contact, no consent or opted out), or the draft changed.
- 502: the provider refused (`send_failed`, retryable), or the outcome is unknown (`send_unknown`). An unknown outcome is settled by `POST /drafts/{id}/reconcile` (or `python -m app.cli.reconcile_sends`), or by a human with `POST /drafts/{id}/resolve-send`. Nothing is ever resent blindly.

`seed_demo` creates one contact per demo sender with email consent, except
`newsletter@example.net` (no consent) and `procurement@northwind.example.org` (opted out).

### Documents (task 1.6)

PDF, PNG and JPEG attachments are stored with their message. Tesseract then reads them, and vendor,
number, dates, total and currency are extracted with a confidence. Anything doubtful is marked
`needs_review`. See [ADR 0008](docs/decisions/0008-document-storage-and-ocr.md).

```bash
brew install tesseract poppler    # macOS; the Docker image already has both
cd api
python -m app.cli.seed_demo       # stores the demo invoices with their emails
python -m app.cli.extract         # validated=… needs_review=… skipped=… failed=…
python -m app.cli.make_documents  # only to rebuild the synthetic PDFs in app/fixtures/documents
```

**Vision LLM instead of Tesseract (opt-in).** The model copies the page as text; the same parser then
reads the fields. With `LLM_PROVIDER=openai` it uses `OPENAI_MODEL`; that path is tested with mocks only.
See [ADR 0010](docs/decisions/0010-vision-ocr-and-eval.md).

```bash
brew install ollama && brew services start ollama
ollama pull qwen3-vl:8b           # 6 GB; needs a current Ollama (tested on 0.40.21)
export LLM_PROVIDER=ollama OLLAMA_VISION_MODEL=qwen3-vl:8b LLM_TIMEOUT_SECONDS=300
python -m app.cli.eval_ocr        # compare the backends first: writes evals/ocr.md
python -m app.cli.extract --backend vision
```

The committed [results](evals/ocr.md) come from only 5 synthetic documents. They show how the backends
did on those five files, not how accurate they are in general.

The eval needs `DATABASE_URL` for the vision model, because every model call is audited. It exits with
1 if any wrong value skipped review.

Emails stored before this feature have no files. To try it on an older database, use a new org:
add `--org docs-demo` to both commands.

The review queue uses the same server and headers as the draft review above:

```bash
curl $H localhost:8000/extractions        # needs_review by default; ?status=validated and so on
curl $H localhost:8000/extractions/<id>
curl $H -X POST localhost:8000/extractions/<id>/approve -d '{"expected_version": 1}'
curl $H -X POST localhost:8000/extractions/<id>/correct -d '{"expected_version": 1, "fields": {"total": "1240.00"}}'
curl $H -X POST localhost:8000/extractions/<id>/reject -d '{"expected_version": 1, "reason": "not an invoice"}'
curl $H -X POST localhost:8000/extractions/<id>/reopen -d '{"expected_version": 1}'   # validated only
curl $H -OJ localhost:8000/extractions/<id>/document
```

Approving as is works for low confidence. A blocking issue such as a missing total answers 422 until
it is corrected. See [ADR 0009](docs/decisions/0009-extraction-review.md) and, for reopen and download,
[ADR 0013](docs/decisions/0013-reopen-and-download.md).

### Knowledge base (task 1.7)

Add your own `.md` or `.txt` files to an org's knowledge base. Emails, phone numbers and long IDs are
masked before anything is stored, your own support contacts included. Drafts search it by meaning and
by words and cite what they use. `seed_demo` loads five synthetic files.

```bash
cd api
python -m app.cli.kb ingest path/to/faq.md      # add, or replace the file of the same name
python -m app.cli.kb search "my order arrived damaged"
python -m app.cli.kb delete faq.md
```

Embeddings use an offline word-hashing baseline (not a model) unless you choose a local one:

```bash
ollama pull nomic-embed-text
export EMBEDDING_PROVIDER=ollama OLLAMA_EMBEDDING_MODEL=nomic-embed-text
```

See [ADR 0014](docs/decisions/0014-knowledge-base-storage.md).

### Public demo (task 2.21)

With `DEMO_MODE=true` and a `DEMO_SECRET` of at least 32 characters, the app serves one page at `/` where a visitor submits an email, reviews the cited draft and checks sample attachments. It needs Postgres and sends nothing. From `api/`:

```bash
alembic upgrade head
python -m app.cli.seed_public_demo   # once; needs Tesseract
uvicorn app.main:app --no-access-log
```

Hosting it for free: [docs/deploy.md](docs/deploy.md). Behind a proxy, set `DEMO_PROXY_HOPS`. Limits and data expiry: [ADR 0015](docs/decisions/0015-public-demo.md).

### LLM provider

Pick the model with environment variables (exported in your shell or injected by Docker Compose;
the code never reads `.env` itself). Each CLI prints the LLM it uses before triaging.

| `LLM_PROVIDER` | Also needs | Notes |
|---|---|---|
| `baseline`, or unset with no model setting | nothing | **Offline keyword baseline, not a model.** Keyword rules that answer in the same JSON, for the demo, tests and as the eval baseline. Its drafts and categories are not model results. |
| `openai` | `OPENAI_API_KEY`, `OPENAI_MODEL` | Chat Completions with strict JSON-schema structured outputs. Optional `OPENAI_BASE_URL`. Set `OPENAI_INPUT_USD_PER_MTOK` and `OPENAI_OUTPUT_USD_PER_MTOK` (USD per million tokens) to record cost; without them cost is stored as unknown (null), not zero. |
| `ollama` | `OLLAMA_MODEL` (triage), `OLLAMA_VISION_MODEL` (vision OCR; no default) | `/api/chat` with a JSON-schema `format`. `OLLAMA_BASE_URL` defaults to `http://localhost:11434`. Cost is recorded as 0 (local hardware). |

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
   It asks for `gmail.readonly` and `gmail.send`. `python -m app.cli.gmail_auth --check` prints
   only the scopes Google granted; if `gmail.send` is missing, run `gmail_auth` again.
4. `python -m app.cli.fetch --days 7` stores new messages (dedup per org and provider), writes an
   `audit_log` row for every fetch, and triages the new messages into pending drafts.

Tests never call Google: they use `FakeMailProvider` and a stubbed Gmail service.

Built with Claude Code; every change is planned, reviewed and tested by me.
