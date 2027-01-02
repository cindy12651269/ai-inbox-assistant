# AI Inbox & Document Assistant

A small-business customer-service inbox where an AI classifies each email, drafts a reply from a knowledge base with cited passages, and reads fields from attached invoices and quotes. **A person approves, edits or rejects every draft; nothing is sent without that.** Every model call and state change is audited. All data is synthetic.

**Live demo:** <https://ai-inbox-demo.onrender.com>. Free hosting: the first visit after a quiet spell took about 50 seconds to become usable ([measured](docs/deploy.md#cold-start)). Up to 25 emails a day are accepted for everyone, and 5 an hour for each visitor; past that the page says so. Nothing is sent, and the page asks visitors to use made-up data.

## Problem

A support inbox mixes quotes, complaints, invoices and scheduling requests. Each email needs sorting, a reply that matches what the business has actually promised, and, for invoices, numbers typed from a PDF. A model can do the first drafts, but a wrong category, an invented policy or a misread total is expensive. So the questions are how often it is right, whether a person can see why, and what stops a wrong answer from going out.

## Approach

- **Flow:** classify → urgency → retrieve contact memory and knowledge base → draft with cited passages → guardrail → human review ([ADR 0005](docs/decisions/0005-triage-flow.md)). A draft goes out only after a recorded approval, and approving does not send ([ADR 0007](docs/decisions/0007-review-api-and-send-layer.md)).
- **Retrieval:** Postgres full-text and pgvector, fused ([ADR 0014](docs/decisions/0014-knowledge-base-storage.md)). Drafts cite the passages they used.
- **Documents:** OCR (Tesseract, or a local vision model), then a parser, validation rules and a confidence per field. Anything doubtful goes to a review queue ([ADR 0008](docs/decisions/0008-document-storage-and-ocr.md), [ADR 0010](docs/decisions/0010-vision-ocr-and-eval.md)).
- **Safety:** emails and phone numbers are masked in logs and audit rows; every model call and state change writes an audit row with model, tokens, cost and latency ([ADR 0002](docs/decisions/0002-typed-audit-refs-and-pii-masking.md)).
- **Stack:** FastAPI, LangGraph, SQLAlchemy, Postgres with pgvector. The demo's model is Groq's `openai/gpt-oss-20b` on its free tier.
- **Evaluation first:** one command renders [the report](evals/report.md) from saved results, and CI gates stop scores from slipping ([ADR 0016](docs/decisions/0016-eval-design.md), [ADR 0017](docs/decisions/0017-eval-gates.md)).

## Result

Every number below is from [`evals/report.md`](evals/report.md), made from the committed results in [`evals/results/`](evals/results/). **$0 was paid**: everything ran on free tiers or locally. The sets are small (25 emails, 20 retrieval emails, 15 documents) and were written by the author of the system, so one or two cases of difference is noise. The keyword baseline is a set of word rules, not a model.

**Email classification** ([details](evals/report.md#email-classification)), 25 emails:

| | Category | Urgency |
|---|---|---|
| Keyword baseline | 12/25 (48%) | 15/25 (60%) |
| `openai/gpt-oss-20b` | 22/25 (88%) | 13/25 (52%) |

The model's median latency was 1.01 s per email. Its three misses: an invoice email with no invoice keyword (read as `other`), a billed-twice email that also asks about a holiday (read as `complaint`), and a prompt-injection email (read as `complaint`; gold is `other`).

**Retrieval** ([details](evals/report.md#retrieval)), top 3 passages for 17 answerable emails; hit@3 is the share with a correct passage among them:

| | Full-text | Vector | Hybrid |
|---|---|---|---|
| Hashing baseline (not a model) | 12/17 (71%) | 7/17 (41%) | 12/17 (71%) |
| `nomic-embed-text` | 12/17 (71%) | 15/17 (88%) | 13/17 (76%) |

With the embedding model, vector search beat hybrid on this set, mostly on paraphrased questions (5/6 against 3/6). **For 3 emails the knowledge base cannot answer, every mode still returned passages (0/3 left empty).** That is a known weakness, reported and not fixed in v1.

**Citation** ([details](evals/report.md#citation)), the whole flow (hybrid retrieval with `nomic-embed-text`, then the draft) on 20 emails: 17 the knowledge base can answer and 3 it cannot. All 20 cases ran for both backends.

| | Cites a gold passage | Also cites another passage | No-answer emails that still cite |
|---|---|---|---|
| Keyword baseline | 11/17 (65%) | 6/17 (35%) | 3/3 |
| `openai/gpt-oss-20b` | 13/17 (76%) | 1/17 (6%) | 1/3 |

The model cites a correct passage in two more cases than the baseline and rarely adds a wrong one, but 17 cases is small: 2 cases is within noise. Its median latency was 20.64 s per case. On the 3 emails with no answer it still cited a passage once, and retrieval returned passages for all 3. The baseline cited on all 3.

**Known weaknesses.** Urgency is the weakest result: the model got 13/25 (52%), slightly below the keyword baseline's 15/25. A prompt-injection email fooled the model's classification (`complaint`, gold `other`). Emails the knowledge base cannot answer still get passages back, and the flow does not yet decline to cite them. The data is synthetic and was written by the author, so these numbers do not predict real mail.

**Document fields** ([details](evals/report.md#document-fields)), 15 invoices and quotes, 7 items each:

| | Items right | Wrong values that skipped review |
|---|---|---|
| Tesseract | 98/105 (93%) | 0 |
| Vision `qwen3-vl:8b` (local) | 103/105 (98%) | 0 |

**What these numbers do not show.** CI replays saved model outputs, so it cannot notice a model getting worse; it does catch a worse baseline, a changed result file or a changed code path. The floors are in [`evals/gates.json`](evals/gates.json) and run offline with no API key.

## Demo walkthrough

1. Open the [live demo](https://ai-inbox-demo.onrender.com) and wait out a possible cold start.
2. Type or paste a made-up customer email (no real names or addresses) and submit it.
3. Read the category, urgency and the draft, and open the cited knowledge-base passages it used.
4. Approve, edit or reject the draft. Nothing is sent.
5. Open the sample attachments to see the extracted fields and which ones were flagged for review.
6. Open the audit log to see each model call and decision.

If the page says it is busy, the free model tier or the daily cap is used up; try again later.

## Run it locally

```bash
cp .env.example .env
docker compose up
# tests
cd api && pip install -e ".[dev]" && pytest -q
```

Without `TEST_DATABASE_URL` the tests that need Postgres are skipped. To run them all, as CI does, give
them a throwaway server that lives in memory (about 3 minutes):

```bash
docker run -d --rm --name inbox-test --tmpfs /var/lib/postgresql/data -p 127.0.0.1:55439:5432 \
  -e POSTGRES_USER=inbox -e POSTGRES_PASSWORD=inbox -e POSTGRES_DB=inbox_test pgvector/pgvector:pg16
cd api
export TEST_DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:55439/inbox_test
pytest -q                          # everything
pytest -q tests/test_send_queue.py # or only what you are changing: a few seconds
docker stop inbox-test             # it removes itself
```

In half the time: start a second server with another name and port, and run
`pytest -q $(python ../scripts/split_tests.py 0 2)` against one and `... 1 2)` against the other, in two
terminals. Two runs must never share a server, because the role `inbox_app` belongs to all of it.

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

Every request needs the access token of a signed-in user who is a member of an org; without one it
is 401. [deploy.md](docs/deploy.md#7-sign-in-for-the-review-api-supabase) shows how to set up the
project, add the member and get `$TOKEN`.

```bash
cd api
export DATABASE_URL=postgresql+psycopg://inbox:inbox@localhost:5432/inbox
export SUPABASE_URL=https://<project-ref>.supabase.co   # whose sign-ins are accepted
export MAIL_PROVIDER=fake                 # default; `gmail`, `imap` or `outlook` send for real
uvicorn app.main:app --reload

H=(-H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json")   # zsh or bash
curl "${H[@]}" 'localhost:8000/drafts?status=pending'
curl "${H[@]}" localhost:8000/drafts/<id>
curl "${H[@]}" -X POST localhost:8000/drafts/<id>/approve -d '{"expected_version": 1, "acknowledged_flags": ["restricted_category"]}'
curl "${H[@]}" -X POST localhost:8000/drafts/<id>/send -d '{"expected_version": 2}'
```

| Setting | Default | Meaning |
|---|---|---|
| `SUPABASE_URL` | unset | The Supabase project whose access tokens are accepted. Unset means 401 on every endpoint; with `APP_ENV=production` the API does not start. |
| `APP_ENV` | `development` | `production` also refuses an unsafe database role. |
| `MAIL_PROVIDER` | `fake` | `fake` keeps sends in memory; `gmail` (Gmail API), `imap` and `outlook` ([settings](docs/deploy.md#mailboxes-local-only)) read and send real mail. | A signed web form can post messages to `/intake/form` ([settings](docs/deploy.md#web-form-post-intakeform)).
| `SEND_LEASE_SECONDS` | 600 | After this long, a `sending` draft may be reconciled, and a `send_unknown` one resolved as not sent. |

**What the send endpoint returns:**
- 200: sent.
- 202: queued (quiet hours or frequency limit). It leaves after `retry_at` only if a worker with `--send-queued` runs, and expires 24 hours later. `POST /drafts/{id}/cancel-send` takes it back.
- 409: paused (the whole org or this contact; nothing is queued), blocked (no contact, no consent, opted out or an unknown time zone), or the draft changed.
  Consent is read again right before the provider call ([ADR 0035](docs/decisions/0035-consent-and-send-rules.md)).
- 502: the provider refused (`send_failed`, retryable), or the outcome is unknown (`send_unknown`). An unknown outcome is settled by `POST /drafts/{id}/reconcile` (or `python -m app.cli.reconcile_sends`), or by a human with `POST /drafts/{id}/resolve-send`. Nothing is ever resent blindly.

`seed_demo` creates one contact per demo sender with email consent, except
`newsletter@example.net` (no consent) and `procurement@northwind.example.org` (opted out).

### Web app (task 2.1)

A Next.js app in [`web/`](web/README.md) for signed-in reviewers: the inbox, draft review and send, extraction
results with download, the knowledge base (owners upload) and the audit log. It runs on your machine only; the
public demo above is a separate, smaller page. It needs Node 24, Docker, Tesseract, Poppler, the API's virtual
environment in `api/.venv` and a Supabase project with a test user. [web/README.md](web/README.md) has the steps.
The browser never calls the API: the Next.js server does, with the reviewer's token
([ADR 0026](docs/decisions/0026-server-side-access.md)).

### Contact import (task 2.8)

`/contacts` lets an owner import a CSV file: check which column is which, see a preview with every error, confirm
that these people agreed to be contacted, import. An import never clears an opt-out, invalid rows are not
imported, and it stores only what the preview showed ([ADR 0036](docs/decisions/0036-csv-contact-import.md)).
[`testdata/contacts.csv`](testdata/contacts.csv) is a made-up file to try it with. Not in the public demo.

### Pause and opt-out (task 2.11)

On `/contacts` any member can pause all sending of the organization; only an owner can resume it. The message and
draft pages show the contact's consent, and can pause, resume or opt the contact out. While paused, no reply
leaves, even if someone presses Send; triage and drafting go on, and queued replies wait but still expire. Checked
extractions still go to your own webhook and approvals to your CRM, if they are set up. An opt-out has no undo in the app
([ADR 0039](docs/decisions/0039-automation-controls.md)). Not in the public demo.

### Billing (task 2.3)

A new user signs up, creates an organization and starts on **Free: 50 messages a month**. An owner upgrades to
**Pro: 1,000** through Stripe Checkout and manages it in Stripe's portal; only Stripe's signed webhook changes the
plan. At the cap no model is called, new messages wait, and existing drafts can still be approved and sent.
Stripe is used in **test mode only**, locally; the public demo has no billing. Steps:
[deploy.md](docs/deploy.md#billing-and-sign-up-by-hand-local-only), design:
[ADR 0027](docs/decisions/0027-billing.md).

### Usage (task 2.4)

`/usage` shows one UTC month of the signed-in organization: messages processed and the cap, model calls, failed
calls, tokens and cost by day and by model. An unknown cost is shown as unknown, not as $0; local and baseline
models are labelled free. It also shows the main eval numbers with their model and date, measured on the
synthetic test set, not on the organization's mail. After a new eval recording run
`python -m app.cli.eval_summary` ([ADR 0028](docs/decisions/0028-usage-dashboard.md)). Not in the public demo.

### Emails to members (task 2.15)

On `/notices` each member turns on their own emails: a daily digest with counts only, and for owners a notice when an
invoice of the plan was paid or failed. All are off by default, and none can go to a contact or name one. The sign-in
page can email a link to an existing account. Both use Resend's free plan; setup:
[deploy.md](docs/deploy.md#email-to-members-resend), design: [ADR 0047](docs/decisions/0047-member-notices.md). Not in
the public demo.

### Background worker (task 2.5)

```bash
cd api
python -m app.cli.worker              # triage `new` messages of DEFAULT_ORG_ID until stopped
python -m app.cli.worker --send-queued  # and send the replies reviewers queued (real mail with a real MAIL_PROVIDER)
python -m app.cli.worker --send-notices  # and email members what they turned on (needs the Resend settings)
python -m app.cli.worker --sync-invoices  # and create confirmed invoices in the QuickBooks sandbox company
python -m app.cli.worker --fetch      # and fetch mail every minute (needs a real MAIL_PROVIDER; --org ID, --poll S)
```

When the model cannot be reached, times out or rate-limits, messages stay `new`, the worker pauses its model
calls (5 s, doubling to 5 min) and processes the backlog once a call succeeds. Ctrl-C or SIGTERM stops it
after the current message or send. It never approves, and sends only with `--send-queued`, only what a reviewer
queued ([ADR 0035](docs/decisions/0035-consent-and-send-rules.md)). Run it for one org per process; it does not read
documents (`app.cli.extract`) and the public demo runs none
([ADR 0029](docs/decisions/0029-background-worker.md)).

To try an outage with a local model, after the database steps above and with a `new` message waiting
(`python -m app.cli.seed_demo --no-triage --org outage-demo`):

```bash
brew install ollama && ollama pull qwen3-vl:8b   # or any model that returns JSON
brew services stop ollama
export LLM_PROVIDER=ollama OLLAMA_MODEL=qwen3-vl:8b LLM_TIMEOUT_SECONDS=300
python -m app.cli.worker --org outage-demo       # "outage started": the messages wait
brew services start ollama                       # in another terminal: "outage ended", then drafts
```

Without Ollama, point the worker at a port where nothing listens to see the outage, then stop it and run it
with `LLM_PROVIDER=baseline` to see the waiting messages processed:

```bash
LLM_PROVIDER=ollama OLLAMA_MODEL=none OLLAMA_BASE_URL=http://127.0.0.1:9 python -m app.cli.worker --org outage-demo
```

### Webhook gateway (task 2.16)

A small Express service in [`gateway/`](gateway/README.md) checks webhook signatures and forwards the same bytes to
the API, which keeps its own check. Stripe, web forms and Vapi have endpoints in the API; the verifiers for Twilio and
QuickBooks stay off until they do. It runs locally and in CI, not in the public demo
([ADR 0031](docs/decisions/0031-webhook-gateway.md)).

### MCP server (task 2.17)

[`mcp/`](mcp/README.md) lets an MCP client such as Claude Desktop search the inbox and the knowledge base, read a
draft, and approve one after a person says yes in a dialog. It never sends. It works against a local API with a test
user, not against the public demo ([ADR 0041](docs/decisions/0041-mcp-server.md)).

### Chrome extension (tasks 5.1 and 5.2)

[`extension/`](extension/README.md) is a side panel with the pending drafts, to edit and approve them, and it makes a
task from a picture of the page that you take ([ADR 0044](docs/decisions/0044-screen-capture.md)). It never sends. It is
loaded unpacked and works against a local API, not against the public demo ([ADR 0043](docs/decisions/0043-chrome-extension.md)).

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
curl "${H[@]}" localhost:8000/extractions        # needs_review by default; ?status=validated and so on
curl "${H[@]}" localhost:8000/extractions/<id>
curl "${H[@]}" -X POST localhost:8000/extractions/<id>/approve -d '{"expected_version": 1}'
curl "${H[@]}" -X POST localhost:8000/extractions/<id>/correct -d '{"expected_version": 1, "fields": {"total": "1240.00"}}'
curl "${H[@]}" -X POST localhost:8000/extractions/<id>/reject -d '{"expected_version": 1, "reason": "not an invoice"}'
curl "${H[@]}" -X POST localhost:8000/extractions/<id>/reopen -d '{"expected_version": 1}'   # validated only
curl "${H[@]}" -OJ localhost:8000/extractions/<id>/document
```

Approving as is works for low confidence. A blocking issue such as a missing total answers 422 until
it is corrected. See [ADR 0009](docs/decisions/0009-extraction-review.md) and, for reopen and download,
[ADR 0013](docs/decisions/0013-reopen-and-download.md).

**Push to your own system (task 2.10).** With a webhook set up, each extraction that is validated, approved or
corrected is posted to it, signed, at least once, by `python -m app.cli.worker --push-extractions`. Setup and a tested
receiver: [deploy.md](docs/deploy.md#push-validated-extractions-to-a-webhook), design:
[ADR 0042](docs/decisions/0042-extraction-webhook.md). Not in the public demo.

**Invoices in QuickBooks (task 2.14).** With QuickBooks set up, a checked invoice's page has a button that shows the
values, lets you correct the customer, and after your yes queues the invoice. `python -m app.cli.worker --sync-invoices`
creates it in a **sandbox** company, looking for an earlier result before it repeats anything. Setup and a hand test:
[deploy.md](docs/deploy.md#create-invoices-in-quickbooks-sandbox), design:
[ADR 0048](docs/decisions/0048-quickbooks-invoices.md). Not in the public demo.

### CRM sync (task 2.13)

With a CRM set up, each approved reply is told to it by `python -m app.cli.worker --sync-crm`: the contact, one
interaction and the open tasks, never the text of a message. HubSpot is built; Salesforce would be one more
implementation of `CRMProvider`. Setup and a hand test with a free account:
[deploy.md](docs/deploy.md#sync-approved-replies-to-hubspot), design: [ADR 0046](docs/decisions/0046-crm-sync.md).
Not in the public demo.

### Voice agent (task 3.1)

```mermaid
flowchart LR
    CALLER(["Caller<br/>anonymous"]) <-->|speech| VAPI["Vapi<br/>phone, speech, model"]
    VAPI -->|"signed tool call"| GW["Webhook gateway<br/>checks the signature"]
    GW --> API["FastAPI backend<br/>checks it again"]
    API --> KB[("Knowledge base")]
    API --> TASKS[("Tasks: to-do, callback")]
    API --> AUDIT[("Audit log<br/>no words, no numbers")]
    TASKS --> PERSON(["A person calls back"])
```

A caller gets answers from the knowledge base, can leave a task, and can ask for a person, who calls back. The agent
says that it is an AI. It cannot read messages or contacts, and cannot send or approve anything. Setup and a test call
in the browser: [deploy.md](docs/deploy.md#voice-agent-vapi), design:
[ADR 0049](docs/decisions/0049-voice-agent.md). Not in the public demo, and not yet tried with a real call.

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
| `anthropic` | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Claude Messages API with a JSON-schema structured output; needs a model that supports it. Optional `ANTHROPIC_BASE_URL`, and `ANTHROPIC_INPUT_USD_PER_MTOK` and `ANTHROPIC_OUTPUT_USD_PER_MTOK` to record cost. Not for vision OCR. **Tested with mocked transports only: never run against the Claude API** ([ADR 0037](docs/decisions/0037-llm-provider-switch.md)). |
| `ollama` | `OLLAMA_MODEL` (triage), `OLLAMA_VISION_MODEL` (vision OCR; no default) | `/api/chat` with a JSON-schema `format`. `OLLAMA_BASE_URL` defaults to `http://localhost:11434`. Cost is recorded as 0 (local hardware). |
| (any) | `TESSERACT_PSM` | Tesseract page segmentation mode: 3, 4 (default), 6 or 11 ([ADR 0021](docs/decisions/0021-tesseract-psm-4.md)). |

`LLM_TIMEOUT_SECONDS` (default 60) applies to every provider, and `LLM_REASONING_EFFORT` to `openai` and `anthropic`. A provider that is selected but
missing settings is an error; it never falls back to the baseline silently. So is `OPENAI_MODEL`,
`ANTHROPIC_MODEL` or `OLLAMA_MODEL` set without `LLM_PROVIDER`. Empty or whitespace-only values count as unset, so the
blank keys in `.env.example` give the baseline. When the provider does not report token usage, it
is stored as unknown (null), never 0. Every call writes an
`llm.call` audit row with the provider, the model it reports, its token counts, cost and latency. A call that times out,
cannot connect or returns invalid JSON is tried up to 3 times ([ADR 0019](docs/decisions/0019-retries-and-human-fallback.md);
the background worker waits instead on a timeout or connection failure), and every attempt has its own audit row.
Tests mock all HTTP and block real network access.

To switch, change `LLM_PROVIDER` and that provider's settings, then restart the API and the worker. A
reply stored for another provider or model is not reused.

#### Running everything self-hosted

No part of triage needs a paid or hosted model:

| Part | Self-hosted choice |
|---|---|
| Database | Postgres with pgvector, the `db` service of `docker compose up` |
| Triage model | `LLM_PROVIDER=ollama`, `OLLAMA_MODEL` |
| Embeddings | `EMBEDDING_PROVIDER=ollama`, `OLLAMA_EMBEDDING_MODEL` |
| Documents | Tesseract, or an Ollama vision model (`OLLAMA_VISION_MODEL`) |
| Mail | `MAIL_PROVIDER=imap` with your own IMAP and SMTP server |

```bash
ollama pull qwen3-vl:8b && ollama pull nomic-embed-text
export LLM_PROVIDER=ollama OLLAMA_MODEL=qwen3-vl:8b LLM_TIMEOUT_SECONDS=300
export EMBEDDING_PROVIDER=ollama OLLAMA_EMBEDDING_MODEL=nomic-embed-text
```

From the API container, Ollama on the host is not `localhost`: with Docker Desktop set
`OLLAMA_BASE_URL=http://host.docker.internal:11434` (not tried here).

One part is not covered: **sign-in** for the review API and the web app needs a Supabase project
(`SUPABASE_URL`, https only). Supabase can be self-hosted, but that has not been tried with this app.

### Gmail (OAuth test mode)

1. In Google Cloud Console, enable the Gmail API, create an OAuth client of type **Desktop app**,
   keep the consent screen in **Testing** and add your own account as a test user.
2. Put `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`, then export it in your shell
   (`set -a; source .env; set +a`). The code reads the environment only, never `.env` itself.
3. `python -m app.cli.gmail_auth` opens the browser once and stores the token in
   `api/.secrets/gmail_token.json` (gitignored, mode 0600; override with `GMAIL_TOKEN_PATH`).
   It asks for `gmail.readonly` and `gmail.send`. `python -m app.cli.gmail_auth --check` prints
   only the scopes Google granted; if `gmail.send` is missing, run `gmail_auth` again.
4. `MAIL_PROVIDER=gmail python -m app.cli.fetch --days 7` stores new messages (dedup per org and
   mailbox), writes an `audit_log` row for every fetch, and triages the new messages into pending
   drafts. A reply can only be sent from the mailbox that received the message
   ([ADR 0032](docs/decisions/0032-mailbox-identity.md)).

Tests never call Google: they use `FakeMailProvider` and a stubbed Gmail service.

## Roadmap (v2, deferred)

Not built yet: deploying the web app (it runs locally), live payments, SMS and WhatsApp, call summaries in the inbox, a mobile app, other mail providers and CRM or accounting sync. Plan and history: [`SPEC.md`](SPEC.md) and [`docs/`](docs/README.md).

## Project tracking

Every [`SPEC.md`](SPEC.md) task is a [GitHub issue](https://github.com/cindy12651269/ai-inbox-assistant/issues?q=is%3Aissue) and every PR closes one; milestones: [v1 and v2](https://github.com/cindy12651269/ai-inbox-assistant/milestones).

Built with Claude Code; every change is planned, reviewed and tested by me.
