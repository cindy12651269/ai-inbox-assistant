import assert from "node:assert/strict";
import { test } from "node:test";

import { fakeApi, gateway, hmac, now, send, STRIPE_SECRET, stripeEnv, stripeHeader } from "./helpers.ts";

const BODY = Buffer.from('{"id":"evt_1","object":"event","livemode":false}');
const ROUTE = "/webhooks/stripe";

test("a signed event is forwarded as it is, with its signature", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const signature = stripeHeader(BODY);
  const reply = await send(url + ROUTE, BODY, {
    "content-type": "application/json; charset=utf-8",
    "stripe-signature": signature,
    authorization: "Bearer not-for-the-api",
    cookie: "session=not-for-the-api",
    "x-forwarded-for": "203.0.113.9",
    "x-request-id": "chosen-by-the-client",
  });

  assert.equal(reply.status, 200);
  assert.equal(reply.body, '{"result":"ok"}');
  const [seen] = api.received;
  assert.ok(seen);
  assert.equal(seen.url, "/billing/webhook");
  assert.equal(seen.method, "POST");
  assert.deepEqual(seen.body, BODY);
  assert.equal(seen.headers["stripe-signature"], signature);
  assert.equal(seen.headers["content-type"], "application/json; charset=utf-8");
  for (const name of ["authorization", "cookie", "x-forwarded-for"]) assert.equal(seen.headers[name], undefined);
  assert.notEqual(seen.headers["x-request-id"], "chosen-by-the-client");
});

const [t0, v1] = stripeHeader(BODY).split(",") as [string, string];
const refused: Record<string, [Buffer, string | undefined]> = {
  "no header": [BODY, undefined],
  "an empty header": [BODY, ""],
  "another secret": [BODY, stripeHeader(BODY, now(), "whsec_other")],
  "an altered body": [Buffer.from(BODY.toString().replace("evt_1", "evt_2")), stripeHeader(BODY)],
  "an altered signature": [BODY, `${t0},${v1.slice(0, -1)}${v1.endsWith("0") ? "1" : "0"}`],
  "a cut signature": [BODY, `${t0},${v1.slice(0, -2)}`],
  "no timestamp": [BODY, v1],
  "no signature": [BODY, t0],
  "another timestamp than the signed one": [BODY, `t=${now() - 1000},${v1}`],
  "a timestamp that is not a number": [BODY, `t=soon,v1=${hmac("sha256", STRIPE_SECRET, "soon.", BODY).digest("hex")}`],
  "only the v0 scheme": [BODY, `${t0},${v1.replace("v1=", "v0=")}`],
  "an old timestamp": [BODY, stripeHeader(BODY, now() - 301)],
  "a timestamp far ahead": [BODY, stripeHeader(BODY, now() + 330)],
};

for (const [name, [body, signature]] of Object.entries(refused)) {
  test(`${name} is refused and never forwarded`, async (t) => {
    const api = await fakeApi(t);
    const { url } = await gateway(t, stripeEnv(api));
    const reply = await send(url + ROUTE, body, signature === undefined ? {} : { "stripe-signature": signature });
    assert.equal(reply.status, 400);
    assert.equal(api.received.length, 0);
  });
}

test("one right signature among several is enough", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const several = `${t0},v1=${"0".repeat(64)},${v1},v0=${"1".repeat(64)}`;
  assert.equal((await send(url + ROUTE, BODY, { "stripe-signature": several })).status, 200);
  assert.equal(api.received[0]?.headers["stripe-signature"], several);
});

test("a timestamp within the tolerance is accepted", async (t) => {
  const api = await fakeApi(t);
  const { url } = await gateway(t, stripeEnv(api));
  const header = stripeHeader(BODY, now() - 290);
  assert.equal((await send(url + ROUTE, BODY, { "stripe-signature": header })).status, 200);
});
