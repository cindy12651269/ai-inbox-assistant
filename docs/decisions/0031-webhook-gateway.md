# ADR 0031: A webhook gateway in front of the API

Date: 2026-12-30 · Status: accepted and built (task 2.16, #31)

## Context

Forms, Twilio, Vapi and QuickBooks will call the API back. Stripe already does, at `POST /billing/webhook`, where the API checks its signature. The task asks for a Node.js service that rejects a bad signature before it reaches the backend.

## Decisions

- **An extra layer, never the only one.** `gateway/` (Express, strict TypeScript, Node 24) checks the signature and forwards the same bytes and signature headers. The API keeps its Stripe check, and every endpoint added for another provider must check the signature itself: nothing makes a caller go through the gateway.
- **One table** (`gateway/src/providers.ts`): route, verifier, secret setting, upstream path. A verifier is the headers it reads and one function over the raw bytes.
- **Off unless configured.** Only Stripe has an endpoint in the API. The others answer 404 until their secret and their upstream path (and for Twilio the public URL) are all set. A part of them stops the start, naming the setting and not its value.
- **Nothing from the request chooses the target.** The upstream address and paths are settings; the query and `Host` are ignored. Only `content-type`, the scheme's signature headers and our own `x-request-id` go on. No redirect is followed, and nothing is retried: the provider does that.
- **Answers:** a bad signature is 400 and never forwarded. An API that is down is 502, slow is 504. The API's status and body are passed through, except a redirect, which is answered 502.
- **Limits:** 256,000 bytes a body (the API's own limit on the Stripe route; 1,000,000 for Vapi, whose report repeats the whole call); 10 s for headers, 15 s for a request, 10 s for the API; 300 requests a minute for each client address, in the memory of one process. Behind a proxy every caller has the proxy's address and shares one limit. A compressed body is refused (415), since it could not be forwarded as verified.
- **Logs** hold a request id, the provider, the status and the duration. Nothing of the request.

## Schemes

Read from the providers' documents on 2026-12-30. Every comparison takes constant time. A timestamp may differ from now by 300 seconds either way.

| Provider | Signed | Sent in | Timestamp | Source |
|---|---|---|---|---|
| Stripe | `<t>.<body>`, HMAC-SHA256 with the endpoint secret, hex | `Stripe-Signature: t=…,v1=…`; any `v1` may match, `v0` is ignored | yes | [Stripe](https://docs.stripe.com/webhooks) |
| Form (ours) | `<timestamp>.<body>`, HMAC-SHA256 with the shared secret, lowercase hex | `X-Form-Timestamp` (Unix seconds), `X-Form-Signature` | yes | this ADR |
| Twilio | public URL, then each form field's name and value, sorted; HMAC-SHA1 with the Auth Token, base64 | `X-Twilio-Signature` | **no** | [Twilio](https://www.twilio.com/docs/usage/webhooks/webhooks-security), [twilio-node](https://github.com/twilio/twilio-node/blob/main/src/webhooks/webhooks.ts) |
| Vapi | `<timestamp>.<body>`, HMAC-SHA256, hex | `X-Signature`, `X-Timestamp` | yes | [Vapi](https://docs.vapi.ai/server-url/server-authentication) |
| QuickBooks | body, HMAC-SHA256 with the verifier token, base64 | `intuit-signature` | **no** | [Intuit](https://static.developer.intuit.com/output_html/qbo/docs/develop/webhooks/configure-webhooks.html), [Java SDK](https://github.com/intuit/QuickBooks-V3-Java-SDK/blob/HEAD/ipp-v3-java-devkit/src/main/java/com/intuit/ipp/services/WebhooksService.java) |

- **Twilio's URL is a setting**, the one typed into Twilio, never built from `Host`. As Twilio's library does, it is tried with and without the port. Shared-key signing (HMAC-SHA256) and JSON bodies (`bodySHA256`) are not supported and are refused.
- **Vapi lets its credential choose** the algorithm, header names and signed format. The credential must be set as in the table, which is Vapi's default. The time is in milliseconds, and only that is read ([ADR 0049](0049-voice-agent.md)). Its older `X-Vapi-Secret` is a password, not a signature, and is not accepted.

## What the API endpoints still have to do

A verified request can be sent again: forever where nothing signed says when it was made, and for five minutes otherwise. Each endpoint must do its work once for each event id:

- **Stripe:** the event `id`; already done (`stripe_events`).
- **Form (#22):** an id the sender puts in the signed body.
- **Twilio:** `MessageSid` or `CallSid` (with the status, for status callbacks). Twilio's signed string has no separators between fields, so the same signature covers other divisions of the same characters, and repeated values count once. The endpoint should require exactly the fields it expects, each once and in their known formats.
- **Vapi:** the call id with the tool call id, and the call id for its end; done ([ADR 0049](0049-voice-agent.md)).
- **QuickBooks:** the `id` of each event in the array. `intuit-created-time` is not signed.

## Not done

Not deployed: local and CI only. The body limit may be low for large QuickBooks batches (its page suggests 2 MB as a common server limit); decide with #29.
