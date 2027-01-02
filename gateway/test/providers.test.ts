// The providers that wait for an API endpoint: form, Twilio, Vapi and QuickBooks.
import assert from "node:assert/strict";
import { test } from "node:test";

import { ConfigError, loadConfig } from "../src/config.ts";
import { PROVIDERS } from "../src/providers.ts";
import { quickbooks } from "../src/verifiers/quickbooks.ts";
import { twilio } from "../src/verifiers/twilio.ts";
import { fakeApi, gateway, hmac, now, send } from "./helpers.ts";

const SECRET = "made-up-test-secret";
const PUBLIC_URL = "https://hooks.example.test/webhooks/twilio?source=test";
const FORM_TYPE = "application/x-www-form-urlencoded";

interface Case {
  route: string;
  env: Record<string, string>;
  body: string;
  altered: string;
  sign: (body: string, secret: string, at?: number) => Record<string, string>;
}

const timestampedSign =
  (signature: string, timestamp: string, unit = 1) =>
  (body: string, secret: string, at = now()) => ({
    "content-type": "application/json",
    [timestamp]: String(at * unit),
    [signature]: hmac("sha256", secret, `${at * unit}.${body}`).digest("hex"),
  });

/** For a body whose names are already in order and each appear once. */
const twilioSignature = (url: string, body: string, secret: string) =>
  hmac("sha1", secret, url, [...new URLSearchParams(body)].map(([name, value]) => name + value).join("")).digest(
    "base64",
  );

const CASES: Record<string, Case> = {
  form: {
    route: "/webhooks/form",
    env: { GATEWAY_FORM_SECRET: SECRET, GATEWAY_FORM_UPSTREAM_PATH: "/intake/form" },
    body: '{"id":"f1","message":"訂單 é"}',
    altered: '{"id":"f2","message":"訂單 é"}',
    sign: timestampedSign("x-form-signature", "x-form-timestamp"),
  },
  twilio: {
    route: "/webhooks/twilio",
    env: {
      GATEWAY_TWILIO_AUTH_TOKEN: SECRET,
      GATEWAY_TWILIO_PUBLIC_URL: PUBLIC_URL,
      GATEWAY_TWILIO_UPSTREAM_PATH: "/intake/twilio",
    },
    body: "Body=%E8%A8%82%E5%96%AE+a%26b&From=%2B15005550006&MessageSid=SM1",
    altered: "Body=%E8%A8%82%E5%96%AE+a%26b&From=%2B15005550006&MessageSid=SM2",
    sign: (body, secret) => ({
      "content-type": FORM_TYPE,
      "x-twilio-signature": twilioSignature(PUBLIC_URL, body, secret),
    }),
  },
  vapi: {
    route: "/webhooks/vapi",
    env: { GATEWAY_VAPI_SECRET: SECRET, GATEWAY_VAPI_UPSTREAM_PATH: "/intake/vapi" },
    body: '{"message":{"type":"end-of-call-report"}}',
    altered: '{"message":{"type":"status-update"}}',
    sign: timestampedSign("x-signature", "x-timestamp", 1000),
  },
  quickbooks: {
    route: "/webhooks/quickbooks",
    env: { GATEWAY_QUICKBOOKS_VERIFIER_TOKEN: SECRET, GATEWAY_QUICKBOOKS_UPSTREAM_PATH: "/intake/quickbooks" },
    body: '[{"specversion":"1.0","id":"e1","type":"qbo.customer.created.v1"}]',
    altered: '[{"specversion":"1.0","id":"e2","type":"qbo.customer.created.v1"}]',
    sign: (body, secret) => ({
      "content-type": "application/json",
      "intuit-signature": hmac("sha256", secret, body).digest("base64"),
    }),
  },
};

test("every provider but Stripe is tested here", () => {
  assert.deepEqual(
    PROVIDERS.map((p) => p.name),
    ["stripe", ...Object.keys(CASES)],
  );
});

for (const [name, { route, env, body, altered, sign }] of Object.entries(CASES)) {
  const upstream = { GATEWAY_UPSTREAM_URL: "http://api.test" };

  test(`${name}: a signed request is forwarded as it is`, async (t) => {
    const api = await fakeApi(t);
    const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
    const headers = sign(body, SECRET);
    assert.equal((await send(url + route, body, { ...headers, authorization: "Bearer no" })).status, 200);
    const [seen] = api.received;
    assert.ok(seen);
    assert.equal(seen.url, `/intake/${name}`);
    assert.deepEqual(seen.body, Buffer.from(body));
    for (const [header, value] of Object.entries(headers)) assert.equal(seen.headers[header], value);
    assert.equal(seen.headers.authorization, undefined);
  });

  test(`${name}: a forged, missing or altered one is refused and never forwarded`, async (t) => {
    const api = await fakeApi(t);
    const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
    const good = sign(body, SECRET);
    const unsigned = Object.fromEntries(Object.entries(good).filter(([h]) => !h.includes("signature")));
    const attempts: [string, Record<string, string>][] = [
      [body, sign(body, "another-made-up-secret")],
      [body, unsigned],
      [body, {}],
      [altered, good],
    ];
    for (const [sent, headers] of attempts) assert.equal((await send(url + route, sent, headers)).status, 400);
    assert.equal(api.received.length, 0);
  });

  test(`${name}: off, it answers 404`, async (t) => {
    const api = await fakeApi(t);
    const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url });
    assert.equal((await send(url + route, body, sign(body, SECRET))).status, 404);
    assert.equal(api.received.length, 0);
  });

  test(`${name}: with any one setting missing, the start stops`, () => {
    assert.equal(loadConfig({ ...upstream, ...env }).providers.length, 1);
    for (const missing of Object.keys(env)) {
      assert.throws(
        () => loadConfig({ ...upstream, ...env, [missing]: "" }),
        (error: unknown) => error instanceof ConfigError && error.message.includes(missing),
      );
    }
  });
}

test("form: a timestamp outside the tolerance, or in another unit, is refused", async (t) => {
  const api = await fakeApi(t);
  const { route, env, body, sign } = CASES["form"] as Case;
  const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
  for (const headers of [
    sign(body, SECRET, now() - 301),
    sign(body, SECRET, now() + 330),
    timestampedSign("x-form-signature", "x-form-timestamp", 1000)(body, SECRET),
  ]) {
    assert.equal((await send(url + route, body, headers)).status, 400);
  }
  assert.equal((await send(url + route, body, sign(body, SECRET, now() - 290))).status, 200);
  assert.equal(api.received.length, 1);
});

test("vapi: the timestamp is in milliseconds, and may not be old", async (t) => {
  const api = await fakeApi(t);
  const { route, env, body, sign } = CASES["vapi"] as Case;
  const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
  const seconds = timestampedSign("x-signature", "x-timestamp");
  assert.equal((await send(url + route, body, sign(body, SECRET))).status, 200);
  assert.equal((await send(url + route, body, sign(body, SECRET, now() - 301))).status, 400);
  assert.equal((await send(url + route, body, seconds(body, SECRET))).status, 400);
  assert.equal(api.received.length, 1);
});

test("vapi: a whole call's report passes, and only this provider may send that much", async (t) => {
  const api = await fakeApi(t);
  for (const [name, size, status] of [
    ["vapi", 900_000, 200],
    ["vapi", 1_000_001, 413],
    ["form", 256_001, 413],
  ] as const) {
    const { route, env, sign } = CASES[name] as Case;
    const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
    const body = "x".repeat(size);
    assert.equal((await send(url + route, body, sign(body, SECRET))).status, status, `${name} ${size}`);
  }
  assert.equal(api.received.length, 1);
});

test("twilio: the Host header plays no part in the signed URL", async (t) => {
  const api = await fakeApi(t);
  const { route, env, body } = CASES["twilio"] as Case;
  const { url } = await gateway(t, { GATEWAY_UPSTREAM_URL: api.url, ...env });
  const headers = (signedUrl: string) => ({
    "content-type": FORM_TYPE,
    host: "attacker.test",
    "x-twilio-signature": twilioSignature(signedUrl, body, SECRET),
  });
  const forHost = "https://attacker.test/webhooks/twilio?source=test";
  assert.equal((await send(url + route, body, headers(forHost))).status, 400);
  assert.equal((await send(url + route, body, headers(PUBLIC_URL))).status, 200);
});

function checkTwilio(publicUrl: string, body: string, signature: string, type = FORM_TYPE): boolean {
  const headers: Record<string, string> = { "content-type": type, "x-twilio-signature": signature };
  return twilio.verify({
    body: Buffer.from(body),
    header: (name) => headers[name],
    secret: "12345",
    publicUrl,
    nowSeconds: 0,
  });
}

// The values of twilio-node's own tests (spec/validation.spec.js). Fields deliberately out of order.
const VECTOR = {
  url: "https://mycompany.com/myapp.php?foo=1&bar=2",
  body: "To=%2B18005551212&From=%2B14158675309&Digits=1234&Caller=%2B14158675309&CallSid=CA1234567890ABCDE",
  signature: "RSOYDt4T1cUTdK1PDd93/VVr8B8=",
};

test("twilio: the official example, with or without the port", () => {
  const { url, body, signature } = VECTOR;
  assert.ok(checkTwilio(url, body, signature));
  assert.ok(checkTwilio(url, body, signature, `${FORM_TYPE}; charset=UTF-8`));
  assert.ok(checkTwilio(url.replace(".com", ".com:443"), body, signature));
  assert.ok(!checkTwilio(url.replace("foo=1", "foo=2"), body, signature));
  assert.ok(!checkTwilio(url, body, signature, "application/json"));
});

test("twilio: a repeated name counts each different value once, in order", () => {
  const form = "z=&A=x2&A=x1&A=x2";
  const sign = (text: string) => hmac("sha1", "12345", "https://a.test/", text).digest("base64");
  assert.ok(checkTwilio("https://a.test/", form, sign("Ax1Ax2z")));
  assert.ok(!checkTwilio("https://a.test/", form, sign("Ax2Ax1Ax2z")));
});

// The values of Intuit's Java SDK test (WebhooksServiceTest).
test("quickbooks: the official example", () => {
  const body =
    '{"eventNotifications":[{"realmId":"1185883450","dataChangeEvent":{"entities":[{"name":"Customer","id":"1","operation":"Create","lastUpdated":"2015-10-05T14:42:19-0700"}]}}]}';
  const check = (sent: string) =>
    quickbooks.verify({
      body: Buffer.from(sent),
      header: () => "JC2GUwciPmRBwEO7WvrRmKqu9tGOKL8FFallocTFi8Q=",
      secret: "b5771f19b12ddb4bcdb9f08bdc50bc63878a",
      publicUrl: "",
      nowSeconds: 0,
    });
  assert.ok(check(body));
  assert.ok(!check(`${body} `));
});

test("twilio: a public URL that is not one stops the start", () => {
  const env = (CASES["twilio"] as Case).env;
  for (const value of ["hooks.example.test/x", "https://u:value-to-hide@a.test/", "https://a.test/#value-to-hide"]) {
    assert.throws(
      () => loadConfig({ GATEWAY_UPSTREAM_URL: "http://api.test", ...env, GATEWAY_TWILIO_PUBLIC_URL: value }),
      (error: unknown) =>
        error instanceof ConfigError &&
        error.message.includes("GATEWAY_TWILIO_PUBLIC_URL") &&
        !error.message.includes("value-to-hide"),
    );
  }
});
