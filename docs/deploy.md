# Deploying the public demo

Live: <https://ai-inbox-demo.onrender.com>

Free hosting: the app on Render, Postgres with pgvector on Neon, the model on Groq. Nothing needs a payment method. Design and limits: [ADR 0015](decisions/0015-public-demo.md).

## Before you start

The demo masks email addresses and phone numbers, not names or street addresses, and pattern matching misses some forms, such as `jane (at) example.com` ([#88](https://github.com/cindy12651269/ai-inbox-assistant/issues/88)). The page tells visitors to use made-up data.

## 1. Groq

Create an account without a payment method, then an API key.

## 2. Neon

Create a project on the free plan, in a region near the Render one. Copy the **direct** connection string (turn connection pooling off). It starts with `postgresql://` and can be pasted as it is. Migrations create the `vector` extension.

## 3. Render

New → Blueprint → this repository. [`render.yaml`](../render.yaml) creates one free Docker web service and asks for:

| Variable | What to enter |
|---|---|
| `DATABASE_URL` | the Neon connection string |
| `MIGRATION_DATABASE_URL` | the owner string, and `inbox_app` in `DATABASE_URL`: do step 6 first |
| `OPENAI_API_KEY` | the Groq key |
| `DEMO_PROXY_HOPS` | `0` for now (step 4) |

It generates `DEMO_SECRET` and sets `DEMO_MODE`, `APP_ENV`, `LLM_PROVIDER`, `OPENAI_MODEL`, `OPENAI_BASE_URL` and `LLM_REASONING_EFFORT`. Render sets `PORT`. On each start the container runs the migrations, loads the synthetic samples if they are missing, and serves.

## 4. Set `DEMO_PROXY_HOPS`

It tells the per-visitor limit where the visitor's address is. Render does not document the number, so read it off:

1. Open the site in a browser.
2. In the Render logs, find `x-forwarded-for entries: N`.
3. Set `DEMO_PROXY_HOPS` to `N` and redeploy.

On Render (Oregon, 2026-12) the log showed 3, so the live demo runs with `DEMO_PROXY_HOPS=3`.

At `0` the limit goes by the address of Render's proxy, so visitors are likely to share one limit of 5 emails an hour: safe but tight.

## 5. Check it

```bash
python3 scripts/smoke_demo.py https://<your-service>.onrender.com
```

It sends one synthetic email and expects a cited draft. Then time a first visit after 15 idle minutes, and update the sentence about the cold start on the page.

## 6. The app's own database role (required)

With `APP_ENV=production` the app and `start.sh` refuse a `DATABASE_URL` role that row level security would not hold back: a superuser, BYPASSRLS, or a table owner. `start.sh` checks before any migration, so a refused deploy leaves the database as it was.

The role is `inbox_app`. On a new deployment, create it before the first deploy (SQL Editor: `CREATE ROLE inbox_app NOLOGIN;`); an existing one already has it from migration `0011`. Secrets are typed only into Neon and Render.

1. Neon → SQL Editor, on the deployed branch. Set any strong throwaway password (Neon refuses weak ones); the role cannot log in yet, and step 2 replaces it:
   ```sql
   ALTER ROLE inbox_app WITH PASSWORD '<throwaway>';
   ```
2. Neon → the branch → Roles → `inbox_app` → Reset password. Neon generates the real one.
3. SQL Editor: `ALTER ROLE inbox_app LOGIN;`
4. Neon → Connect: same branch and database, role `inbox_app`, connection pooling off. Copy the string.
5. Render → the service → Environment: `MIGRATION_DATABASE_URL` is the owner string, `DATABASE_URL` the `inbox_app` one. Save both in one go and deploy.
6. Check: the deploy log says `database role check passed`, the page loads, one email gets a draft that you can approve, and right after that this shows a row for `inbox_app`:
   ```sql
   SELECT usename, count(*) FROM pg_stat_activity WHERE datname = current_database() GROUP BY usename;
   ```

### Taking row level security off again

In this order; older code cannot start on a newer revision, and this code refuses the owner role.

1. From a checkout that has migration `0012`, typing the owner string at the prompt (zsh):
   ```bash
   cd api && read -rs "MIGRATION_DATABASE_URL?owner URL: " && export MIGRATION_DATABASE_URL && alembic downgrade 0011; unset MIGRATION_DATABASE_URL
   ```
   This only drops the policies; no data changes.
2. Revert the merge of the change that added them, at once: a restart of the current code would add them again.

The Neon restore branch made before the upgrade is the last resort: it loses what was written since.

## 7. Sign-in for the review API (Supabase)

The public demo needs none of this. The review API accepts Supabase access tokens; with `APP_ENV=production` it does not start without `SUPABASE_URL`. Dashboard labels may have moved since this was written.

1. Create a free Supabase project. Only its sign-in is used; the data stays in Postgres here.
2. JWT Keys (project settings): the current signing key must be asymmetric (ECC P-256 or RSA). If the project still uses the legacy secret, "Migrate JWT secret", then "Rotate keys". Check that this lists a key with `ES256` or `RS256`:
   ```bash
   curl -s https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
   ```
3. Authentication: turn off "Allow new users to sign up".
4. Authentication → Users → add a user with an email and password, confirmed. Use a synthetic address. Copy the User UID.
5. Note the project URL and the publishable key (`sb_publishable_…`). The app needs no secret or `service_role` key; do not copy one anywhere.

### Check a real sign-in

From the repository root, with Docker running:

```bash
api/.venv/bin/python scripts/check_sign_in.py
```

It asks for the project URL, the publishable key and the test user (the password is not shown), makes a fresh local database `inbox_auth`, starts the API as `inbox_app` and prints PASS or FAIL for four requests. Nothing but that local database is used or kept.

For the web app, `python -m app.cli.local_web` does the local setup ([web/README.md](../web/README.md)); it runs the API as `inbox_app`, so row level security applies.

### Try it locally (zsh)

```bash
docker compose up -d db
cd api
export MIGRATION_DATABASE_URL=postgresql://inbox:inbox@localhost:5432/inbox   # the local compose database
export DATABASE_URL=$MIGRATION_DATABASE_URL
export SUPABASE_URL=https://<project-ref>.supabase.co
alembic upgrade head
python -m app.cli.create_org --org acme --user-id <UID> --role owner
uvicorn app.main:app
```

In a second terminal:

```bash
export SUPABASE_URL=https://<project-ref>.supabase.co
read -rs "PW?password: "
TOKEN=$(printf '{"email":"<the address>","password":"%s"}' "$PW" \
  | curl -s "$SUPABASE_URL/auth/v1/token?grant_type=password" -H "apikey: <publishable key>" \
    -H "Content-Type: application/json" --data @- \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["access_token"])'); unset PW
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOKEN" http://localhost:8000/drafts   # 200
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/drafts                                    # 401
```

## Cold start

Measured once on the live demo (2026-12-14, after a night idle; Render and Neon both in Oregon), from the first request:

| Step | Seconds |
|---|---|
| Page arrives | 42.6 |
| Demo usable (page, assets, session started) | 50.4 |
| Cited draft for one email | 54.6 |

## What the free plans mean

- Render sleeps after 15 minutes without traffic and takes about a minute to wake, plus the start steps above. It has 512 MB of memory and no lasting disk. Everything kept is in Postgres.
- Neon sleeps when idle and wakes on the next connection.
- Expired visitor data is deleted the next time someone uses the demo (a health check does not count).

## Limits

Measured on Groq `openai/gpt-oss-20b`, reasoning effort `low`, 1,024 output tokens at most per call, three calls per email (2026-12-13, synthetic emails):

| Email body, characters | Tokens |
|---|---|
| 66 | 1,428 |
| 79 | 1,503 |
| 105 | 1,495 |
| 1,219 | 2,491 |

Median 1,499, largest 2,491. A 2,000-character email, the longest accepted, was not measured; 3,500 is set aside for one.

| Setting | Default | Why |
|---|---|---|
| `DEMO_DAILY_CAP` | 25 | 25 × 3 = 75 requests, of the 100 a day this account allows |
| `DEMO_REQUESTS_PER_DAY` | 75 | counts every email as 3 requests, whatever the email cap says |
| `DEMO_TOKENS_PER_DAY` | 140,000 | 70% of the free 200K a day |
| `DEMO_TOKENS_PER_MINUTE` | 7,500 | under the free 8K a minute; also holds the demo to 3 emails a minute |
| `DEMO_RESERVE_TOKENS` | 3,500 | held for an email until its real usage is known |
| `DEMO_VISITOR_HOURLY_CAP` | 5 | per address |

Groq allows this account **10 requests a minute and 100 a day** (seen 2026-12-14; check the Limits page of your own account). An email makes up to 3, so at most 3 emails a minute. With emails of 1,428 tokens or more, `DEMO_TOKENS_PER_MINUTE` refuses a fourth as busy. Raising it, or lowering `DEMO_RESERVE_TOKENS`, can break that. If Groq refuses anyway (the eval shares the account), the visitor sees a busy message and the call is not retried.

The defaults apply on Render without a change there. If `DEMO_DAILY_CAP` was added by hand in the dashboard, delete it.

Measure again after changing the model, the prompts or the knowledge base:

```bash
cd api && LLM_PROVIDER=openai OPENAI_MODEL=openai/gpt-oss-20b OPENAI_BASE_URL=https://api.groq.com/openai/v1 \
  LLM_REASONING_EFFORT=low LLM_MAX_OUTPUT_TOKENS=1024 python -m app.cli.measure_demo
```

with `OPENAI_API_KEY` exported in that shell.

## Billing in Stripe test mode (local only)

In the Stripe dashboard, in test mode: add a Pro product with a monthly price and switch on the customer portal. Install the Stripe CLI.

Terminal 1. Forward events; it prints the webhook secret (`whsec_…`). Read the key, never type it inline:

Paste each block on its own: a `read` takes whatever is pasted after it as its value.

```sh
read -rs STRIPE_API_KEY && export STRIPE_API_KEY
```

```sh
stripe listen --forward-to localhost:8000/billing/webhook
```

Terminal 2, from `api/`. The secret key (`sk_test_…`):

```sh
read -rs STRIPE_SECRET_KEY && export STRIPE_SECRET_KEY
```

The webhook secret from terminal 1:

```sh
read -rs STRIPE_WEBHOOK_SECRET && export STRIPE_WEBHOOK_SECRET
```

The Pro price id (`price_…`):

```sh
read -r STRIPE_PRICE_PRO && export STRIPE_PRICE_PRO
```

```sh
.venv/bin/python -m app.cli.local_web
```

### Sign-up by hand (local only)

This uses your real Supabase project. Sign-ups are on only for the test: while they are, anyone with the publishable key can make an account there.

1. Supabase → Authentication → Sign In / Providers: turn **Allow new users to sign up** on and, under the Email provider, **Confirm email** off. Save.
2. Start the API and the web app as in [web/README.md](../web/README.md#run-it).
3. In a private window open <http://localhost:3000/sign-up>. Sign up with a made-up address and a new throwaway password. If Supabase refuses a made-up domain, use an address of your own.
4. You see **Create your organization**. Enter a made-up name. You land in an empty inbox, and the header shows the name and `owner`.
5. Sign out and sign in again: the inbox, not the form.
6. Sign out, then sign up with the same address again: the answer must not say that the account exists.
7. **Turn Allow new users to sign up off again** and save. Signing up now says that sign-up is turned off.
8. Optional: delete the test user under Authentication → Users. Its local organization goes with `local_web --reset`.
