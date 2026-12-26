# ADR 0027: Billing in Stripe test mode, and the monthly cap

Date: 2026-12-26 · Status: accepted (task 2.3, #18); schema built, the rest follows the [plan](../plans/2.3-billing-plan.md)

## Context

A new user must be able to sign up, upgrade with a Stripe test card and see the cap change. Until now only the database owner could make an org, and nothing counted messages.

## Decisions (part 1: schema, migration 0014)

- **Three org tables**, with forced RLS like the others: `usage` (one row per message counted), `subscriptions` (one per org; no row means Free) and `stripe_events` (handled events). `inbox_app` may not delete from any of them, nor update `usage` or `stripe_events`.
- **One door for a new org:** `create_own_org(name)`, `SECURITY DEFINER`. It takes the user from `app.user_id`, checks the name, makes the id and adds the org and an `owner` row. It cannot name an existing org, and a member cannot get a second one. `inbox_app` keeps SELECT only on `orgs` and `members`. `PUBLIC` cannot call it; names are qualified and `pg_temp` is last in `search_path`.
- **The function's inserts pass forced RLS** by INSERT policies for the migration's own role (`CURRENT_USER`), whatever a host calls it. That role already owns the tables, so this gives it nothing it could not take.
- **Org ids it makes are letters only:** an id with digits can look like a phone number to the audit log, which refuses it.
- **Downgrade refuses** while a subscription or usage row exists: dropping usage would give every org its cap again.

## Limits

- One person can open several accounts and so get several Free caps. Accepted for test mode.
- The app can set any `app.user_id` and `app.org_id` (ADR 0025): the function stops mistakes, not a compromised server.
