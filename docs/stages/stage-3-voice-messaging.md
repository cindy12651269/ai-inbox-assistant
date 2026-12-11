# Stage 3 — Voice, SMS & WhatsApp

**Milestone:** [Stage 3 Voice/SMS/WhatsApp](https://github.com/cindy12651269/ai-inbox-assistant/milestone/3) · **Project:** Stage 3 — Voice, SMS & WhatsApp

## Goal

Prove the voice agent works on a real phone system and plugs into the same RAG, tasks and human review flow; add SMS and WhatsApp.

**Acceptance:** in a recorded real call the agent answers from the KB, hands off to a human, and the summary lands in the inbox; the README diagram shows the voice provider and the backend; one contact's email, SMS, WhatsApp and calls form one timeline.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 3.1 Voice agent on free credits (Vapi or Retell) or Twilio trial; KB search, create task, handoff | #36 | | Todo |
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
