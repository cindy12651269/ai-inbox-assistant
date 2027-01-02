# Stage 5 — Chrome Extension & Fine-tuning

**Milestone:** v2 (see [`SPEC.md`](../../SPEC.md)) · **Project:** Stage 5 — Chrome Extension & Fine-tuning

## Goal

Add a browser side panel, user-triggered screen understanding, and a custom fine-tuned model.

**Acceptance:** approving a draft in the extension updates the web app; a screen capture creates a summary task in the inbox; the eval report gains a fine-tuned model column.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 5.1 Manifest V3 side panel: pending drafts, approve/edit | #45 | #197 | Done |
| 5.2 User-triggered captureVisibleTab → vision LLM summary → task | #46 | This PR | Done |
| 5.3 LoRA fine-tune of a small classifier, served via Ollama, compared in eval report | #47 | | Todo |

## Out of scope

- Publishing to the Chrome Web Store.

## Dev log

### 2027-01-02 — 5.2: a picture of the page becomes a task

A keyboard shortcut takes a picture of the page beside the panel, the person sees it and who will read it, a vision model proposes a title and an urgency, and the person creates the task ([ADR 0044](../decisions/0044-screen-capture.md)). New: `activeTab` in the manifest, `GET` and `POST /screen-summary`, and a read-only list of open tasks in the web app. `ocr/vision.py` now shares its one model call with the new reader; documents are read as before. No migration. Tests: `test_screen_api.py`, `extension/test/capture.test.ts`, and `extension/e2e/capture.spec.ts` with a fake model. No real model has read a screen yet, and the real shortcut is to be checked by hand ([extension/README.md](../../extension/README.md)).

### 2027-01-01 — 5.1: Chrome side panel

`extension/` lists the pending drafts and lets a reviewer edit and approve them ([ADR 0043](../decisions/0043-chrome-extension.md), setup, GIF and hand test in [extension/README.md](../../extension/README.md)). It has `sidePanel`, `storage` and two addresses, keeps the sign-in in memory only, and has no send, reject or cancel. In the API only the audit word is new: `via: extension`, on approve and edit. No CORS rule and no migration. Tests: `extension/test/` (a fake backend), `extension/e2e/` (the built extension against the real API and web app, with accessibility checks) and `test_api.py`. Not in the demo, which has no sign-in. The toolbar button and the real side panel are still to be checked by hand.
