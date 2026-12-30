// What the gateway does for every provider: paths, methods, limits, the API's answers and the logs.
import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { gzipSync } from "node:zlib";

import { MAX_BODY_BYTES, rateLimiter } from "../src/limits.ts";
import { fakeApi, gateway, send, STRIPE_SECRET, stripeEnv, stripeHeader } from "./helpers.ts";

const ROUTE = "/webhooks/stripe";
const signed = (body: Buffer | string) => ({ "stripe-signature": stripeHeader(body) });

test("bytes that are not ASCII, or not text at all, arrive unchanged", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const bodies = [Buffer.from('{"note":"訂單 é 📦 \\u00e9"}\r\n'), Buffer.from([0, 255, 254, 10, 13, 128])];
  for (const body of bodies) assert.equal((await send(url + ROUTE, body, signed(body))).status, 200);
  assert.deepEqual(
    api.received.map((r) => r.body),
    bodies,
  );
});

test("a body over the limit is refused and never forwarded", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const atLimit = Buffer.alloc(MAX_BODY_BYTES, "a");
  assert.equal((await send(url + ROUTE, atLimit, signed(atLimit))).status, 200);
  const over = Buffer.alloc(MAX_BODY_BYTES + 1, "a");
  assert.equal((await send(url + ROUTE, over, signed(over))).status, 413);
  assert.equal(api.received.length, 1);
});

test("a compressed body is refused, since it could not be forwarded as verified", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const body = gzipSync("{}");
  const reply = await send(url + ROUTE, body, { ...signed("{}"), "content-encoding": "gzip" });
  assert.equal(reply.status, 415);
  assert.equal(api.received.length, 0);
});

test("only POST is accepted", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  for (const method of ["GET", "PUT", "DELETE", "PATCH", "OPTIONS"]) {
    const reply = await send(url + ROUTE, "", {}, method);
    assert.equal(reply.status, 405, method);
    assert.equal(reply.headers["allow"], "POST");
  }
  assert.equal(api.received.length, 0);
});

test("unknown paths are 404", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  for (const path of ["/", "/webhooks", "/webhooks/other", "/webhooks/stripe/", "/Webhooks/Stripe", "/billing/webhook"]) {
    assert.equal((await send(url + path, "{}", signed("{}"))).status, 404, path);
  }
  assert.equal(api.received.length, 0);
});

test("a provider that is off answers 404", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url });
  assert.equal((await send(url + ROUTE, "{}", signed("{}"))).status, 404);
  assert.equal(api.received.length, 0);
});

test("the query and the Host header do not choose where a request goes", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const reply = await send(`${url}${ROUTE}?to=http://other.test/x`, "{}", { ...signed("{}"), host: "other.test" });
  assert.equal(reply.status, 200);
  assert.equal(api.received[0]?.url, "/billing/webhook");
  assert.equal(api.received[0].headers.host, new URL(api.url).host);
});

test("the API's status and body are passed through, without retrying", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  for (const status of [201, 400, 413, 500, 502, 503]) {
    api.answer = { ...api.answer, status, body: `{"detail":"${status}"}` };
    const reply = await send(url + ROUTE, "{}", signed("{}"));
    assert.deepEqual([reply.status, reply.body], [status, `{"detail":"${status}"}`]);
  }
  assert.equal(api.received.length, 6);
});

test("a redirect is not followed and asks the provider to retry", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  api.answer = { ...api.answer, status: 307, headers: { location: `${api.url}/elsewhere` } };
  const reply = await send(url + ROUTE, "{}", signed("{}"));
  assert.equal(reply.status, 502);
  assert.equal(reply.headers["location"], undefined);
  assert.equal(api.received.length, 1);
});

test("an API that is down is 502", async (t) => {
  const closed = createServer();
  closed.listen(0, "127.0.0.1");
  await once(closed, "listening");
  const { port } = closed.address() as AddressInfo;
  closed.close();
  const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: `http://127.0.0.1:${port}`, STRIPE_WEBHOOK_SECRET: STRIPE_SECRET });
  assert.equal((await send(url + ROUTE, "{}", signed("{}"))).status, 502);
});

test("a slow API is 504", async (t) => {
  const api = await fakeApi(t);
  api.answer.delayMs = 2000;
  const { url } = await gateway(t, stripeEnv(api), { upstreamTimeoutMs: 100 });
  assert.equal((await send(url + ROUTE, "{}", signed("{}"))).status, 504);
});

test("an address over the rate limit is 429 until the window ends", async (t) => {
  const api = await fakeApi(t);
  let time = 0;
  const { url } = await gateway(t, stripeEnv(api), { limiter: rateLimiter(2, 60_000, () => time) });
  const status = async () => (await send(url + ROUTE, "{}", signed("{}"))).status;
  assert.deepEqual([await status(), await status(), await status()], [200, 200, 429]);
  assert.equal((await send(url + ROUTE, "{}")).headers["retry-after"], "60");
  assert.equal((await send(`${url}/health`, "", {}, "GET")).status, 200);
  time = 60_000;
  assert.equal(await status(), 200);
  assert.equal(api.received.length, 3);
});

test("the log has the provider, status, duration and a request id, and nothing of the request", async (t) => {
  const api = await fakeApi(t);
  const { url, logs } = await gateway(t, stripeEnv(api));
  const printed: unknown[][] = [];
  for (const method of ["log", "error", "warn"] as const) t.mock.method(console, method, (...args: unknown[]) => printed.push(args));
  const body = '{"email":"someone@example.com","note":"private words"}';
  await send(`${url}${ROUTE}?token=in-the-query`, body, signed(body));
  await send(url + ROUTE, body, { "stripe-signature": "t=1,v1=forged-signature" });
  await send(url + ROUTE, Buffer.alloc(MAX_BODY_BYTES + 1, "s"), {});
  await send(`${url}/someone@example.com`, body);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(
    logs.map((l) => [l.provider, l.status]),
    [["stripe", 200], ["stripe", 400], ["stripe", 413], ["none", 404]],
  );
  for (const entry of logs) assert.deepEqual(Object.keys(entry), ["requestId", "provider", "status", "durationMs"]);
  assert.equal(api.received[0]?.headers["x-request-id"], logs[0]?.requestId);
  assert.deepEqual(printed, []);
  const text = JSON.stringify(logs);
  for (const secret of [STRIPE_SECRET, "someone@", "private words", "forged-signature", "in-the-query", "127.0.0.1"]) {
    assert.ok(!text.includes(secret), secret);
  }
});
