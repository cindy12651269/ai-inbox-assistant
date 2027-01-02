# Webhook gateway

Checks a webhook's signature and forwards it, unchanged, to the API ([ADR 0031](../docs/decisions/0031-webhook-gateway.md)). An extra layer: the API checks Stripe's signature again. Not deployed.

## Run it with `stripe listen`

Node 24. Stripe in test mode, and the API set up for billing as in [deploy.md](../docs/deploy.md#billing-and-sign-up-by-hand-local-only).

```bash
stripe listen --forward-to localhost:8080/webhooks/stripe   # prints a whsec_… secret
```

Set that secret as `STRIPE_WEBHOOK_SECRET` for the API (port 8000) **and** for the gateway, then in another terminal:

```bash
cd gateway && npm ci && npm run build
export GATEWAY_UPSTREAM_URL=http://127.0.0.1:8000
read -rs STRIPE_WEBHOOK_SECRET && export STRIPE_WEBHOOK_SECRET
npm start
```

Upgrade on the web app's billing page. The gateway logs one line for each event, with status 200.

With Compose: `docker compose --profile gateway up` (port 8080, on this machine only; the secret comes from your environment or `.env`). Run outside a container, the gateway listens on all interfaces.

## Settings

| Setting | Needed | Meaning |
|---|---|---|
| `GATEWAY_UPSTREAM_URL` | always | The API's address, with no path |
| `GATEWAY_PORT` | no (8080) | |
| `STRIPE_WEBHOOK_SECRET` | for Stripe | Route `/webhooks/stripe` → `/billing/webhook` |
| `GATEWAY_FORM_SECRET`, `GATEWAY_FORM_UPSTREAM_PATH` | both, for forms | `/webhooks/form` |
| `GATEWAY_TWILIO_AUTH_TOKEN`, `GATEWAY_TWILIO_PUBLIC_URL`, `GATEWAY_TWILIO_UPSTREAM_PATH` | all, for Twilio | `/webhooks/twilio`; the URL exactly as typed into Twilio |
| `GATEWAY_VAPI_SECRET`, `GATEWAY_VAPI_UPSTREAM_PATH` | both, for Vapi | `/webhooks/vapi` |
| `GATEWAY_QUICKBOOKS_VERIFIER_TOKEN`, `GATEWAY_QUICKBOOKS_UPSTREAM_PATH` | both, for QuickBooks | `/webhooks/quickbooks` |

A provider with none of its settings is off (404). With only some, the gateway does not start. The API has endpoints for Stripe, forms (`GATEWAY_FORM_UPSTREAM_PATH=/intake/form`) and Vapi (`GATEWAY_VAPI_UPSTREAM_PATH=/voice/vapi`); leave the others off.

**Vapi:** create an HMAC credential with SHA256, signature header `x-signature`, timestamp header `x-timestamp`, payload format `{timestamp}.{body}`, hex. All are its defaults. The API also needs `VOICE_ORG_ID` and checks the same signature itself ([ADR 0049](../docs/decisions/0049-voice-agent.md), setup in [deploy.md](../docs/deploy.md#voice-agent-vapi)).

**Signing a form:** the body is JSON with `id` (the sender's own id of the submission, 1–64 of `A-Za-z0-9_-`), `email`, `message` and optionally `subject`, and nothing else. The API also needs `FORM_ORG_ID` and checks the same signature itself ([ADR 0032](../docs/decisions/0032-mailbox-identity.md)). Test vectors: [`testdata/form-signature-vectors.json`](../testdata/form-signature-vectors.json).

```bash
t=$(date +%s); body='{"id":"f1","email":"maria.lopez@example.com","subject":"Hours","message":"hello"}'
sig=$(printf '%s.%s' "$t" "$body" | openssl dgst -sha256 -hmac "$GATEWAY_FORM_SECRET" | awk '{print $NF}')
curl -X POST localhost:8080/webhooks/form -H 'Content-Type: application/json' \
  -H "X-Form-Timestamp: $t" -H "X-Form-Signature: $sig" --data-binary "$body"
```

## Add a provider

1. Read its current documentation. Write `src/verifiers/<name>.ts`: the headers it reads and `verify` over the raw bytes, with `sameSignature` and, if it signs a time, `isFresh`.
2. Add a row to `src/providers.ts`.
3. Add a case to `test/providers.test.ts` (valid, forged, missing, altered, off, half configured), with the provider's own test vector if it publishes one.
4. Add its settings here and in `docker-compose.yml`, and its scheme to the ADR.
5. The API endpoint must check the signature too and deduplicate by event id.

## Checks

```bash
npm run lint && npm run typecheck && npm test && npm run build
cd ../api && pytest -q tests/test_gateway_e2e.py   # through the gateway to the real API
```
