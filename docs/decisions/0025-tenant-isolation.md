# ADR 0025: Tenant isolation in the database

Date: 2026-12-23 · Status: accepted, being built (task 2.2, #17)

## Context

Org isolation is only `WHERE org_id` in application code. Task 2.2 moves it into Postgres with Row Level Security. This ADR grows with each of its PRs.

## Decisions (part 1: ownership, migration 0010)

- **Every row that belongs to an org says so.** `audit_log` gets a nullable `org_id`. NULL means a system row: the demo's limits and expiry, which must outlive visitors. `record()` takes the org from `refs["org_id"]`.
- **Foreign keys cannot cross orgs.** Postgres does not apply RLS to foreign-key checks, so drafts, tasks, attachments and extractions reference their parent by `(id, org_id)`.
- **The migration never repairs data.** An orphan or cross-org row aborts it with counts, before any change.
- **Backfill** fills `org_id` from `payload.org_id`, else from the object `entity` names. What is left is logged as counts by action, known system actions apart from unresolved ones.

## Consequences

- Code older than 0010 cannot start on a database at 0010 (`alembic upgrade head` does not know the revision): downgrade first, then revert.
- Rows written by the old instance during a rolling deploy have no `org_id`; the backfill runs again when the policies are added.
