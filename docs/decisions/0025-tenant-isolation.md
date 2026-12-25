# ADR 0025: Tenant isolation in the database

Date: 2026-12-23 · Status: accepted, built (task 2.2, #17)

## Context

Org isolation is only `WHERE org_id` in application code. Task 2.2 moves it into Postgres with Row Level Security.

## Decisions (part 1: ownership, migration 0010)

- **Every row that belongs to an org says so.** `audit_log` gets a nullable `org_id`. NULL means a system row: the demo's limits and expiry, which must outlive visitors.
- **Foreign keys cannot cross orgs.** Postgres does not apply RLS to foreign-key checks, so drafts, tasks, attachments and extractions reference their parent by `(id, org_id)`.
- **The migration never repairs data.** An orphan or cross-org row aborts it with counts, before any change.
- **Backfill** fills `org_id` from `payload.org_id`, else from the object `entity` names. What is left is logged as counts by action, known system actions apart from unresolved ones.

## Decisions (part 2: the org of a session)

- **The org is kept on the SQLAlchemy session** (`db.org.bind_org`) and sent as `set_config('app.org_id', …, true)` when each transaction begins. It is transaction-local, so a commit, a rollback or a pooled connection cannot carry it over. Nothing is sent to SQLite.
- **Entry points bind**, services do not guess: request identity, the demo cookie, command-line `--org`, and the retrieval classes that open their own sessions. `org_scope` switches for a block (shared demo samples, expiry).
- **An audit row must have an org.** `record()` takes `refs["org_id"]`, else the session's org, and raises if there is neither or they differ. Only `demo.reserve`, `demo.settle`, `demo.purge` and `demo.purge_failed` write NULL, with `system=True`.

## Decisions (part 3: two roles, migration 0011)

- **The app gets `inbox_app`**, not the owner: an owner, a superuser or a BYPASSRLS role ignores policies. Migrations keep the owner through `MIGRATION_DATABASE_URL`; `start.sh` unsets it before the app's processes start.
- **The migration creates the role NOLOGIN, with no password.** An operator enables it. The downgrade revokes grants and keeps the role.
- **Grants:** read and write on the app's tables; no UPDATE on `audit_log`; nothing on `alembic_version`. The default for later tables is read-only, so `orgs` and `members` cannot become writable by omission. A test lists every table's grants.
- **Nothing was enforced by this part;** the role check came with the policies (part 4).
- **Limit:** the owner URL is still in the host's environment; only the app's processes do not hold it.

## Decisions (part 4: policies, migration 0012)

- **RLS enabled and forced** on the ten org tables and `audit_log`. Policy: `org_id = NULLIF(current_setting('app.org_id', true), '')` for reads and writes, so no org means no rows.
- **`audit_log`:** read own org; insert own org or NULL; no update; delete only for the bound org when it is an expired `demo_sessions` row.
- **Not covered:** `demo_sessions` and `demo_usage` belong to no org. A catalog test fails for any other table without `org_id`, forced RLS and a policy.
- **Production refuses an unsafe role**, in `start.sh` before any migration and again when the app starts.
- **Limits:** the app can set any org, so this stops forgotten filters, not SQL injection or a compromised server. Local Docker Compose connects as a superuser, so it is not protected there. A later data migration runs under forced RLS: it must check that its owner role bypasses it, or it will see no rows.

## Decisions (part 5: sign-in, migration 0013)

- **Supabase Auth only;** the data stays on Neon. A token is checked here against the project's JWKS: ES256 or RS256, `iss`, `aud=authenticated`, `exp` and `sub` required.
- **Keys** are cached 10 minutes and fetched at most once per 30 seconds, so unknown key ids cannot drive requests to Supabase. A stale key is never used: if a needed fetch fails, the request is refused.
- **Org and role come from `members` only,** read under `app.user_id`. One org per user. No row: 403.
- **`orgs` and `members` are read-only for the app,** which sees its own membership and bound org. `app.cli.create_org` writes them as the owner; it never moves a user or changes a role.
- **Limit:** tokens are checked here, not looked up at Supabase. See part 6 for what ends access. `owner` and `reviewer` have the same permissions for now.

## Decisions (part 6: sign-in is the only identity)

- **The access token is the only identity, in every environment.** No token, a bad one or no `SUPABASE_URL` is 401, whatever `APP_ENV` says or leaves unsaid. No header, setting or environment turns this off.
- **Clock leeway:** 10 seconds on the token's times, for a difference between this host's clock and Supabase's. An expired token therefore works for up to 10 seconds more.
- **Signing out does not revoke:** a signed-out user's access token stays valid until it expires (plus the leeway). The same holds for a deleted Supabase user.
- **Removing a membership does:** `members` is read on every request, so deleting the row refuses the very next one (403).
- **The token is checked before the body** (#145): the routers of signed-in endpoints use `TokenFirstRoute`, so a caller without a valid token gets 401 (503 without keys) whatever the body holds.
- **Not part of this task:** the sign-in screen (#16, which sends the token this check reads) and self-service sign-up. Members are added with `app.cli.create_org`.
- **Tests** sign tokens with keys made in the test; `scripts/check_sign_in.py` checks a real project by hand.

## Consequences

- A new session that writes org data must bind first; `test_org_call_sites.py` checks today's entry points with database triggers.

- Code older than 0010 cannot start on a database at 0010 (`alembic upgrade head` does not know the revision): downgrade first, then revert.
- Rows written by the old instance during a rolling deploy have no `org_id`; the backfill runs again when the policies are added.
