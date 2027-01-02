# Docs

Planning, architecture and history for AI Inbox & Document Assistant. [`SPEC.md`](../SPEC.md) is the definition of done; these docs explain the plan behind it and record how each stage was built.

| Document | What it covers |
|---|---|
| [plan.md](plan.md) | Goals, definition of done, stage overview, out of scope |
| [architecture.md](architecture.md) | Entry points, backend, external services, monorepo layout, core tables |
| [deploy.md](deploy.md) | Deploying the public demo on free hosting, and its measured limits |
| [stages/stage-1-core.md](stages/stage-1-core.md) | Stage 1: Gmail, AI triage, human review, documents, RAG, eval |
| [stages/stage-2-saas.md](stages/stage-2-saas.md) | Stage 2: web app, multi-tenancy, billing, integrations, deploy |
| [stages/stage-3-voice-messaging.md](stages/stage-3-voice-messaging.md) | Stage 3: voice, SMS, WhatsApp |
| [stages/stage-4-mobile.md](stages/stage-4-mobile.md) | Stage 4: Expo app |
| [stages/stage-5-extension-ml.md](stages/stage-5-extension-ml.md) | Stage 5: Chrome extension and fine-tuning |
| [stages/stage-6-security.md](stages/stage-6-security.md) | Stage 6: security review and hardening |
| [decisions/](decisions/) | Architecture decision records (ADRs) |

## Decisions

| ADR | Title |
|---|---|
| [0001](decisions/0001-mail-provider-interface.md) | Mailbox access behind a `MailProvider` interface |
| [0002](decisions/0002-typed-audit-refs-and-pii-masking.md) | Typed audit refs alongside PII-masked payloads |
| [0003](decisions/0003-python-3-12.md) | Python 3.12 for the backend |
| [0004](decisions/0004-synthetic-data-only.md) | Synthetic data only |
| [0005](decisions/0005-triage-flow.md) | Triage flow |
| [0006](decisions/0006-triage-hardening.md) | Triage hardening |
| [0007](decisions/0007-review-api-and-send-layer.md) | Review API and send layer |
| [0008](decisions/0008-document-storage-and-ocr.md) | Document storage, OCR and field extraction |
| [0009](decisions/0009-extraction-review.md) | Extraction review |
| [0010](decisions/0010-vision-ocr-and-eval.md) | Vision LLM OCR and the OCR eval |
| [0011](decisions/0011-voice-provider-order.md) | Voice provider order |
| [0012](decisions/0012-parser-doubt-rules.md) | Parser doubt rules |
| [0013](decisions/0013-reopen-and-download.md) | Reopen and document download |
| [0014](decisions/0014-knowledge-base-storage.md) | Knowledge base storage and embeddings |
| [0015](decisions/0015-public-demo.md) | Public demo: limits, and expiry that deletes audit rows |
| [0033](decisions/0033-microsoft-sign-in.md) | Sign in with Microsoft |
| [0034](decisions/0034-azure-template.md) | The Azure template |
| [0035](decisions/0035-consent-and-send-rules.md) | Consent checked twice; held-back sends are queued; nothing goes out past the send layer |
| [0036](decisions/0036-csv-contact-import.md) | A CSV import never clears an opt-out, and does only what its preview showed |
| [0040](decisions/0040-ci-security-scans.md) | Security scans in CI, and one list of exceptions |
| [0041](decisions/0041-mcp-server.md) | An MCP server that reads, and approves only with a person's yes |
| [0042](decisions/0042-extraction-webhook.md) | Checked extractions go to one signed webhook, at least once |
| [0043](decisions/0043-chrome-extension.md) | A Chrome side panel that approves and edits, with few permissions |
| [0044](decisions/0044-screen-capture.md) | A picture of the screen is taken and sent only when a person says so |
| [0045](decisions/0045-faster-ci.md) | Faster CI: one migrated database that tests copy, and tests shared among parallel jobs |
| [0046](decisions/0046-crm-sync.md) | The CRM hears of approved replies, through an outbox, without their text |
| [0047](decisions/0047-member-notices.md) | Emails to our own members go through Resend, never to a contact |
| [0048](decisions/0048-quickbooks-invoices.md) | A person confirms an invoice, and a worker creates it in a QuickBooks sandbox company |
| [0049](decisions/0049-voice-agent.md) | A voice agent with three tools, for a caller nobody knows |

## How tracking works

- Every SPEC task has a GitHub issue (`[1.4] …`), labelled `stage:N`, `type:*`, `area:*`, and in the `v1` or `v2` milestone.
- Each stage has a GitHub Project with a Status field (Todo / In Progress / Done).
- One PR per task, on a `task/<id>-<slug>` branch, with `Closes #<issue>` in the body. The same PR ticks `SPEC.md` and updates the stage file here.
- Low-severity review findings become `type:follow-up` issues.
