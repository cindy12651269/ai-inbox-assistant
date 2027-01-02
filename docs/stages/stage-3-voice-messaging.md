# Stage 3 — Voice, SMS & WhatsApp

**Milestone:** v2 (see [`SPEC.md`](../../SPEC.md)) · **Project:** Stage 3 — Voice, SMS & WhatsApp

## Goal

Prove the voice agent works on a real phone system and plugs into the same RAG, tasks and human review flow; add SMS and WhatsApp.

**Acceptance:** in a recorded real call the agent answers from the KB, hands off to a human, and the summary lands in the inbox; the README diagram shows the voice provider and the backend; one contact's email, SMS, WhatsApp and calls form one timeline.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 3.1 Voice agent on free credits (Vapi or Retell) or Twilio trial; KB search, create task, handoff | #36 | This PR | Done (with a fake caller; the recorded call is made by hand) |
| 3.2 Call summary + transcript → inbox review flow | #37 | | Todo |
| 3.3 Twilio two-way SMS; STOP opts out everywhere | #38 | | Todo |
| 3.4 WhatsApp Cloud API: same memory, KB and review flow | #39 | | Todo |
| 3.5 One timeline per contact across email, SMS, WhatsApp, calls | #40 | | Todo |
| 3.6 Optional: second voice path, compared with 3.1 | #41 | | Todo |

## Out of scope

- Upgrading Twilio to paid, buying numbers, publishing a number for customers, outbound calls.

## Dev log

Each task PR adds an entry here: what shipped, key decisions, review findings and fixes, test count, how to verify.

### 2026-12-11 — Planning: voice provider order

Free-credit platforms or the Twilio trial come first; OpenAI Realtime is optional with a spending cap ([ADR 0011](../decisions/0011-voice-provider-order.md)). No code changes.

### 2027-01-02 — 3.1: a voice agent on Vapi

Vapi runs the call and calls three tools on `POST /voice/vapi`, through the gateway: search the knowledge base, add a task, ask for a callback ([ADR 0049](../decisions/0049-voice-agent.md), setup in [deploy.md](../deploy.md#voice-agent-vapi)). The signature is checked twice, the org comes from the settings, and a repeated tool call makes no second task. Tool calls, the length and the cost of a call are audited without a word of it. No migration: the audit rows have ids made from the call's ids. The assistant's configuration is `voice/assistant.json`. Tests: `test_voice.py` (SQLite, and Postgres as `inbox_app`, with a fake caller), `test_architecture.py`, `test_gateway_e2e.py` and the gateway's `vapi-vectors.test.ts`.

Still open for the stage's acceptance: the recorded call, which is made by hand, and the summary in the inbox (3.2).
