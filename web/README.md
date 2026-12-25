# Web app for review (task 2.1)

Next.js (App Router), Tailwind and shadcn/ui. The browser never calls the API: the Next.js server does
([ADR 0026](../docs/decisions/0026-server-side-access.md)). Synthetic data only; local use only for now.

Needs Node 24, Docker, the API's virtual environment (`api/.venv`) and a Supabase project with a test
user ([deploy.md](../docs/deploy.md#7-sign-in-for-the-review-api-supabase)).

Settings go in `web/.env.local` (never committed):

| Variable | Meaning |
|---|---|
| `API_URL` | The review API: `http://127.0.0.1:8000` |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_…`. Never a secret or `service_role` key. |

All three are read on the server only.

## Run it

Terminal 1, the API with its own local database `inbox_web` and synthetic data:

```sh
cd api
.venv/bin/python -m app.cli.local_web      # asks for the project URL and your test user's UID
```

It keeps the data between runs; `--reset` drops `inbox_web` only. Each start gives the local
`inbox_app` database role a new random password.

Terminal 2:

```sh
cd web
npm ci
npm run dev        # http://localhost:3000
```

Sign in with the test user's email and password.

## Checks

```sh
npm run lint && npm run typecheck && npm test && npm run build
```

## Browser tests

Playwright drives the built app against the real API with fake mail and baseline models, and a
stand-in for Supabase Auth (`api/tests/e2e_server.py`). Nothing outside this machine is called, and
`.env.local` is overridden. Needs Docker and `api/.venv`; the tests drop and remake the local
database `inbox_e2e`, and give the local `inbox_app` role a new password (restart `local_web` if it
is running).

```sh
docker compose up -d db                 # from the repository root
cd web
npx playwright install chromium         # once
npm run build && npm run e2e
```

Ports 3100, 8100 and 54321 must be free.
