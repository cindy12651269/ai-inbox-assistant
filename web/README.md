# Web app for review (task 2.1)

Next.js (App Router), Tailwind and shadcn/ui. The browser never calls the API: the Next.js server does
([ADR 0026](../docs/decisions/0026-server-side-access.md)). Synthetic data only; local use only for now.

Needs Node 24.

```sh
npm ci
npm run dev        # http://localhost:3000
npm run lint && npm run typecheck && npm test && npm run build
```

Settings go in `web/.env.local` (never committed):

| Variable | Meaning |
|---|---|
| `API_URL` | The review API, e.g. `http://127.0.0.1:8000`. Server only. |
