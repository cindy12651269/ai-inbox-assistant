# Web app for review (task 2.1)

Next.js (App Router), Tailwind and shadcn/ui. The browser never calls the API: the Next.js server does
([ADR 0026](../docs/decisions/0026-server-side-access.md)). Synthetic data only; local use only for now.

| Page | What a reviewer does there |
|---|---|
| `/sign-up` | A new user makes an account, then an organization of their own |
| `/` | Inbox, then a message, its attachments and its contact: consent, pause, opt-out |
| `/drafts/{id}` | Approve, edit or reject a draft; send it after a confirmation |
| `/extractions` | Check, correct, approve or reject extracted fields; download the file; confirm an invoice for QuickBooks, if it is set up |
| `/knowledge-base` | List the documents; an owner uploads `.md` or `.txt` (the same name replaces) |
| `/contacts` | Pause all sending (an owner resumes it). An owner imports contacts and their consent from a CSV file, after a preview |
| `/usage` | A month of messages, model calls, tokens and cost, and the eval results |
| `/audit` | Read the audit log, filtered by action or entity; no message or model text |
| `/notices` | Turn one's own emails on or off: the daily digest and, for an owner, invoice notices |
| `/billing` | Plan and this month's use; an owner upgrades or manages it on Stripe (test mode) |

Needs Node 24, Docker, Tesseract and Poppler (`brew install tesseract poppler`), the API's virtual
environment (`api/.venv`) and a Supabase project with a test
user ([deploy.md](../docs/deploy.md#7-sign-in-for-the-review-api-supabase)).

Settings go in `web/.env.local` (never committed):

| Variable | Meaning |
|---|---|
| `API_URL` | The review API: `http://127.0.0.1:8000` |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_…`. Never a secret or `service_role` key. |
| `MICROSOFT_SIGN_IN` | `true` shows "Sign in with Microsoft". Unset: no button, and its routes answer 404 |
| `EMAIL_LINK_SIGN_IN` | `true` shows "Email me a link". Unset: no button |
| `APP_ORIGIN` | This site's address as you open it, e.g. `http://localhost:3000`. Needed with either button; https except for localhost |

All are read on the server only. The last three need the setup in
deploy.md: [Microsoft](../docs/deploy.md#8-sign-in-with-microsoft-needs-a-microsoft-directory),
[link by email](../docs/deploy.md#email-to-members-resend).

## Run it

Terminal 1, the API with its own local database `inbox_web` and synthetic data:

```sh
cd api
.venv/bin/python -m app.cli.local_web      # asks for the project URL and your test user's UID
```

Each start reads any sample attachment not yet read, so there are extractions to review.
It keeps the data between runs; `--reset` drops `inbox_web` only. Each start gives the local
`inbox_app` database role a new random password.

Terminal 2:

```sh
cd web
npm ci
npm run dev        # http://localhost:3000
```

Sign in with the test user's email and password.

Billing needs the three `STRIPE_*` variables in terminal 1; without them the page shows the plan and no
buttons. The whole hand test, sign-up included, is in [deploy.md](../docs/deploy.md#billing-and-sign-up-by-hand-local-only).

## Checks

```sh
npm run lint && npm run typecheck && npm test && npm run build
```

## Browser tests

Playwright drives the built app against the real API with fake mail and baseline models, and a
stand-in for Supabase Auth (`api/tests/e2e_server.py`). They include axe checks and a 375 px width pass, and 320 px for the sign-in and notices pages. Nothing outside this machine is called, and
`.env.local` is overridden. Needs Docker, Tesseract, Poppler and `api/.venv`; the tests drop and remake the local
database `inbox_e2e`, and give the local `inbox_app` role a new password (restart `local_web` if it
is running).

```sh
docker compose up -d db                 # from the repository root
cd web
npx playwright install chromium         # once
npm run build && npm run e2e
```

Ports 3100, 8100 and 54321 must be free.

## Try every send outcome by hand

This needs no Supabase project: it is the browser tests' stand-in, with fake mail. From the
repository root:

```sh
docker compose up -d db
(cd api && .venv/bin/python -m tests.e2e_server)        # terminal 1: drops and remakes inbox_e2e
```

```sh
cd web                                                  # terminal 2
export API_URL=http://127.0.0.1:8100 SUPABASE_URL=http://127.0.0.1:54321 SUPABASE_PUBLISHABLE_KEY=sb_publishable_e2e
npm run build && npm run start                          # these win over .env.local
```

Sign in at <http://localhost:3000> as `owner@example.com` with `e2e-only-password` (`reviewer@example.com`,
same password, is a member who is not an owner). Approve a draft,
then use **Send…**. The API's clock starts at 12:00 UTC. In a third terminal, before a send:

```sh
steer() { curl -s -o /dev/null -w '%{http_code}\n' -d "$2" http://127.0.0.1:54321/test/$1; }  # 204 is good
steer fail-next '{"mode":"rejected"}'            # send failed; it can be sent again
steer fail-next '{"mode":"timeout_after_send"}'  # unknown; Reconcile finds it
steer fail-next '{"mode":"timeout_not_sent"}'    # unknown; Reconcile does not find it
steer advance '{"seconds":700}'                  # then "It was not sent" is accepted
steer advance '{"seconds":36000}'                # 22:00: quiet hours queue it (-36000 to go back)
```

Stripe is a stand-in there too: the Upgrade button leads to Stripe's real address with a made-up id,
which shows an error page. Play the payment with `steer stripe/pay '{"session":"cs_1"}'`.

The digest from `newsletter@example.net` has no consent, so its send is blocked.
