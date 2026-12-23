# ADR 0025: Tenant isolation in the database

Date: 2026-12-23 · Status: accepted, being built (task 2.2, #17)

## Context

Org isolation is only `WHERE org_id` in application code. Task 2.2 moves it into Postgres with Row Level Security. This ADR grows with each of its PRs.

## Decisions (part 1: ownership, migration 0010)

- **Every row that belongs to an org says so.** `audit_log` gets a nullable `org_id`. NULL means a system row: the demo's limits and expiry, which must outlive visitors.
- **Foreign keys cannot cross orgs.** Postgres does not apply RLS to foreign-key checks, so drafts, tasks, attachments and extractions reference their parent by `(id, org_id)`.
- **The migration never repairs data.** An orphan or cross-org row aborts it with counts, before any change.
- **Backfill** fills `org_id` from `payload.org_id`, else from the object `entity` names. What is left is logged as counts by action, known system actions apart from unresolved ones.

## Decisions (part 2: the org of a session)

- **The org is kept on the SQLAlchemy session** (`db.org.bind_org`) and sent as `set_config('app.org_id', …, true)` when each transaction begins. It is transaction-local, so a commit, a rollback or a pooled connection cannot carry it over. Nothing is sent to SQLite.
- **Entry points bind**, services do not guess: request identity, the demo cookie, command-line `--org`, and the retrieval classes that open their own sessions. `org_scope` switches for a block (shared demo samples, expiry).
- **An audit row must have an org.** `record()` takes `refs["org_id"]`, else the session's org, and raises if there is neither or they differ. Only `demo.reserve`, `demo.settle`, `demo.purge` and `demo.purge_failed` write NULL, with `system=True`.

## Consequences

- A new session that writes org data must bind first; `test_org_call_sites.py` checks today's entry points with database triggers.

- Code older than 0010 cannot start on a database at 0010 (`alembic upgrade head` does not know the revision): downgrade first, then revert.
- Rows written by the old instance during a rolling deploy have no `org_id`; the backfill runs again when the policies are added.
