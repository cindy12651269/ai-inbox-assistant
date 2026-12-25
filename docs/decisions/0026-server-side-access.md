# ADR 0026: The web app reaches the API from its server only

Date: 2026-12-25 · Status: accepted (task 2.1, #16)

## Context

The review app shows mail, drafts and extracted text, and acts with the reviewer's Supabase access token. A token or API call in the browser would expose both to any script on the page.

## Decisions

- **The browser never calls the API.** Server Components read, Server Actions write, one route handler downloads documents. `API_URL` is server-only (`lib/config.ts`), and there is no CORS.
- **The session is in cookies** that scripts cannot read: HttpOnly, SameSite=Lax, Secure in production. No Supabase client runs in the browser.
- **The API decides.** `proxy.ts` refreshes cookies and sets headers; it is not the access check. Every read and write passes the user's token to the API, which checks it and takes org and role from `members`.
- **Nothing is shared between users:** pages are rendered per request and sent `no-store`.
- **Outside text is plain text.** A nonce-based Content-Security-Policy, a lint ban on `dangerouslySetInnerHTML`, no links built from mail or document text, none of it in browser storage.

## Consequences

- Every page is dynamic; none can be cached or pre-rendered.
- A new need to call the API from the browser would need CORS and a readable token, and a new decision.
- The web app and the review API run locally only for now; deploying them is a separate issue.

## Status of the build

Part 4 set up `API_URL`, the policy, the lint ban and per-request rendering. Part 5 added sign-in:

- A Server Action signs in with `@supabase/ssr`; sign-out ends this session only (`scope=local`) and removes its cookies whatever Supabase answers. As with the API (ADR 0025), an access token copied before sign-out stays valid until it expires.
- `proxy.ts` refreshes a session that is about to expire and marks that response `no-store`.
- `next` after sign-in is a path on this site only (`lib/next-path.ts`).
- Local runs use `python -m app.cli.local_web`: its own database `inbox_web`, the API as `inbox_app` with `APP_ENV=production`, fake mail and baseline models.

Parts 8 to 10 added review, sending and extractions:

- **The reviewer's text is never thrown away** by an answer of the API: the draft page keeps it in the
  page (not in storage), and after an ended sign-in with unsaved text it offers a new tab, not a redirect.
- **A send is confirmed in a native `<dialog>`** that shows recipient, subject, body and whether mail is
  real. A dialog library would add styles that the Content-Security-Policy refuses. The subject comes
  from the API (`reply_subject` on a draft), so the rule exists once.
- **Extraction review (part 10)** keeps only what the reviewer typed, so untouched boxes follow the
  current values after a conflict. A document is downloaded through `/extractions/{id}/document` on the
  web app, which passes on an attachment only, never stored. The page links to it with a plain `<a>`,
  so nothing fetches it ahead: every download is audited.
- **Each send, reconcile and resolve is one call.** A 409 or 502 with an `outcome` is that outcome; a
  409 with only `detail` is a refusal. Anything unclear is shown as uncertain, with the draft as the
  server now holds it; if that cannot be read, no send is offered until a reload.
- **Browser tests steer the fake mail and the API's clock** through test-only calls on the stand-in's
  port (`api/tests/e2e_server.py`). Nothing of this is in the app.
