# 0020 — Contact memory

- **Status:** Accepted (plan approved 2026-12-17)
- **Date:** 2026-12-17, task 1.8 (#12)
- **Builds on:** [ADR 0005](0005-triage-flow.md) (the flow already takes a `ContactMemory`), [ADR 0007](0007-review-api-and-send-layer.md) (reviewer identity, optimistic versions)

## Context

Drafts should use what the team knows about a contact: preferences, past decisions, human corrections. The flow already asks a `ContactMemory` for items and puts them in the draft prompt; until now the stand-in returned none.

## Decision

**Table `contact_memories`** (migration 0008): `id`, `org_id`, `contact_key`, `text` (1 to 500 characters, stored masked), `source` (`message` | `review_edit` | `manual`, CHECK), `source_ref` (message or draft id), `created_by`, timestamps, `version`. Index on `(org_id, contact_key)`.

**No address is stored in the table, the API or the audit log.** The handle is `contact_key = sha256(org_id + ":" + lowercased address)`. It is **pseudonymous, not anonymous**: the hash is unsalted, so anyone who can guess an address can confirm a key. It keeps addresses out of URLs, access logs and audit rows; it does not protect against someone who already holds a list of addresses. The contact of a new memory is found from a message of the same org (`message_id`), so a client never sends an address. A salted or keyed hash would hide more but could not be checked offline; revisit with 2.2 (auth).

**Org scoping.** Every service function takes `org_id` and filters on it; another org's memory is "not found", not "forbidden".

**Optimistic locking.** `version` starts at 1. Update and delete need the version the caller read; a mismatch is `VersionConflict` (HTTP 409 in PR 2). Both are `UPDATE/DELETE ... WHERE id AND org_id AND version`, so two reviewers cannot overwrite each other.

**Delete is a hard delete.** The row is gone, so no query can recall it. The audit row keeps the id, the source and the version, never the text. Drafts already written keep what they used; they hold memory ids only.

**Recall** is the k most recently changed memories of the sender in the org (`updated_at`, then `created_at`, then text; never the random id). It is not semantic search. The flow's `triage.retrieve` audit row already lists the ids used.

**Consent for storing memory.** SPEC.md has consent rules only for *sending* ("per-channel consent, cross-channel opt-out, quiet hours, frequency limits"; tasks 1.2, 2.9, 2.11). It says nothing on storing facts about a sender. Reading it safely:

- a memory written **manually by a reviewer** (`manual`) is always allowed: a person decided to write it;
- a memory of source `message` or `review_edit` needs a recorded contact (a `contacts` row) with consent on at least one channel and no opt-out.

Opting out later does not delete memories automatically (that is a data-deletion rule for 2.11); a reviewer can delete them. Revisit when 2.9 and 2.11 define consent precisely.

**Audit** (`memory.create`, `memory.update`, `memory.delete`): ids, `contact_key`, source, text lengths and the names of changed fields. Never the text, never an address. Text is masked with `domain.pii.mask` before it is stored.

**Demo.** The memory routes are not mounted in the public demo (ADR 0015) until #88's limits exist. The demo's expiry purge covers the table, because it deletes every org-scoped table.

**Downgrade of 0008 refuses while any memory exists** (like 0004), so people's data is never dropped by a downgrade. Delete or export first.

## Consequences

- PR 1: table, rules, service, recall wired into the flow. PR 2: the API (view, edit, delete with versions). PR 3: the explicit `remember` field on a draft edit; nothing is remembered automatically.
- A contact with no message in the org cannot get a manual memory (the contact is found from a message).
- Recency recall can return old facts over a more relevant one. Fine for 1.8.
