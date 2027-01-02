# ADR 0027: Billing in Stripe test mode, and the monthly cap

Date: 2026-12-26 · Status: accepted and built (task 2.3, #18), following the [plan](../plans/2.3-billing-plan.md)

- **Amended by:** [ADR 0045](0045-member-notices.md) (the webhook also reads `invoice.paid` and `invoice.payment_failed`, to notify owners; they never change a plan)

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

## Decisions (part 2: the cap)

- **Caps** (`domain/billing.py`): Free 50 and Pro 1,000 messages a UTC calendar month. `active`, `trialing` and `past_due` are Pro.
- **Who is metered:** an org with a row in `orgs`. Demo visitors have none. A command-line run for an org without one is not metered (operator only).
- **In the claim's transaction:** claim first, then count under a per-org advisory lock of its own class, and roll the claim back if there is no room. A lost claim or an already triaged message adds nothing and is "skipped".
- **Once per message:** a message with a `usage` row runs again at the cap; a failed run stays counted.
- **At the cap** no model is called, the message stays as it was and `triage.capped` records `used` and `cap`. `triage_new` records it once, then runs only counted messages.

## Decisions (part 3: Stripe)

- The webhook's signature is its only way in; live-mode events and live keys are refused.
- State is fetched, not taken from the event; `retrieved_at` is taken before the fetch, and only a newer one is stored.
- The event id is stored in the same transaction as its effect.
- A subscription that is not Pro never replaces another that is.
- One subscription per org: idempotency keys for the customer and the session, an open session is used again, and `incomplete`, `unpaid` and `paused` go to the portal.
- Stripe replays a key's first answer for 24 hours, so the keys hold what may change: the org's `created_at`, and for a session the previous session id, the price id and the base URL. The stored session id stays after payment, so an upgrade after a cancellation has a new key.

## Decisions (part 4: sign-up)

- `POST /orgs` is the one endpoint for a signed-in user with no membership. The user is the token's `sub`; only the name is read from the body. The org and its `org.create` audit row are one transaction, and the row holds no name or email.
- A second org is refused by the `members` primary key, so two requests at once make one (409 for the other).
- The web app shows **Create your organization** when `/me` answers 403, which there means no membership.
- **One message for every refused sign-up.** With "Confirm email" off, a new address is signed in and a used one is not, so someone trying addresses can still infer which have accounts. No wording can hide that; confirmation mail (#30) would.
- The web app asks for 8 characters or more; Supabase's own password rules also apply.

## Decisions (part 5: the billing page)

- **The page grants nothing.** Back from Checkout it says the payment is being confirmed until the stored plan is Pro.
- **Buttons follow the role and `can_upgrade` / `can_manage`;** the API refuses anyone else. The actions read nothing from the browser and redirect only to the URL the API answered.
- **`form-action` allows `checkout.stripe.com` and `billing.stripe.com`:** a form sent before the page's script loads is answered with a redirect there, which `'self'` alone would block.
- **`waiting`** counts the org's `new` messages that have no `usage` row, at the cap only.
