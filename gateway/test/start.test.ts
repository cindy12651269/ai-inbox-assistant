// The settings, and the process: what stops a start, /health and SIGTERM.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { test, type TestContext } from "node:test";

import { ConfigError, loadConfig } from "../src/config.ts";
import type { Provider } from "../src/providers.ts";
import { stripe } from "../src/verifiers/stripe.ts";
import { fakeApi, send, stripeHeader } from "./helpers.ts";

const UPSTREAM = "http://api.test:8000";

/** A provider whose path is a setting, as the ones without an endpoint yet have. */
const LATER: Provider = {
  name: "later",
  route: "/webhooks/later",
  verifier: stripe,
  secretSetting: "LATER_SECRET",
  upstream: { setting: "LATER_PATH" },
};

test("a provider that is off needs no setting", () => {
  const config = loadConfig({ GATEWAY_UPSTREAM_URL: UPSTREAM, STRIPE_WEBHOOK_SECRET: "  " }, [LATER]);
  assert.deepEqual(config.providers, []);
  assert.equal(config.port, 8080);
});

test("a configured provider goes to the configured upstream and path", () => {
  const env = { GATEWAY_UPSTREAM_URL: UPSTREAM, LATER_SECRET: "made-up", LATER_PATH: "/intake/later" };
  assert.equal(loadConfig(env, [LATER]).providers[0]?.target.href, "http://api.test:8000/intake/later");
});

const bad: Record<string, [Record<string, string>, string]> = {
  "no upstream": [{}, "GATEWAY_UPSTREAM_URL"],
  "an upstream that is no address": [{ GATEWAY_UPSTREAM_URL: "value-to-hide" }, "GATEWAY_UPSTREAM_URL"],
  "an upstream that is not http": [{ GATEWAY_UPSTREAM_URL: "ftp://value-to-hide" }, "GATEWAY_UPSTREAM_URL"],
  "an upstream with a path": [{ GATEWAY_UPSTREAM_URL: `${UPSTREAM}/value-to-hide` }, "GATEWAY_UPSTREAM_URL"],
  "an upstream with credentials": [{ GATEWAY_UPSTREAM_URL: "http://u:value-to-hide@api.test" }, "GATEWAY_UPSTREAM_URL"],
  "a port that is no number": [{ GATEWAY_UPSTREAM_URL: UPSTREAM, GATEWAY_PORT: "value-to-hide" }, "GATEWAY_PORT"],
  "a secret without a path": [{ GATEWAY_UPSTREAM_URL: UPSTREAM, LATER_SECRET: "value-to-hide" }, "LATER_PATH"],
  "a path without a secret": [{ GATEWAY_UPSTREAM_URL: UPSTREAM, LATER_PATH: "/value-to-hide" }, "LATER_SECRET"],
  "a path that names another host": [
    { GATEWAY_UPSTREAM_URL: UPSTREAM, LATER_SECRET: "x", LATER_PATH: "//value-to-hide/x" },
    "path of later",
  ],
  "a path that climbs": [
    { GATEWAY_UPSTREAM_URL: UPSTREAM, LATER_SECRET: "x", LATER_PATH: "/a/../value-to-hide" },
    "path of later",
  ],
};

for (const [name, [env, named]] of Object.entries(bad)) {
  test(`${name} stops the start, naming the setting and not its value`, () => {
    assert.throws(
      () => loadConfig(env, [LATER]),
      (error: unknown) => {
        assert.ok(error instanceof ConfigError);
        assert.ok(error.message.includes(named), error.message);
        assert.ok(!error.message.includes("value-to-hide"), error.message);
        return true;
      },
    );
  });
}

function server(t: TestContext, env: Record<string, string>) {
  const child = spawn(process.execPath, ["src/server.ts"], {
    cwd: new URL("..", import.meta.url),
    env: { PATH: process.env["PATH"], ...env },
  });
  t.after(() => child.kill("SIGKILL"));
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk: Buffer) => (stdout += chunk.toString()));
  child.stderr.on("data", (chunk: Buffer) => (stderr += chunk.toString()));
  return { child, out: () => stdout, err: () => stderr };
}

test("the process exits with the message and no value", async (t) => {
  const { child, err } = server(t, { GATEWAY_UPSTREAM_URL: "value-to-hide" });
  const [code] = (await once(child, "close")) as [number];
  assert.equal(code, 1);
  assert.match(err(), /gateway not started: GATEWAY_UPSTREAM_URL/);
  assert.ok(!err().includes("value-to-hide"));
});

test("SIGTERM lets the request in progress finish, then exits", async (t) => {
  const api = await fakeApi(t);
  api.answer.delayMs = 500;
  const { child, out } = server(t, {
    GATEWAY_UPSTREAM_URL: api.url,
    GATEWAY_PORT: "0",
    STRIPE_WEBHOOK_SECRET: "whsec_test_only",
  });
  await once(child.stdout, "data");
  const { port } = JSON.parse(out().split("\n")[0] as string) as { port: number };
  const url = `http://127.0.0.1:${port}`;
  assert.equal((await send(`${url}/health`, "", {}, "GET")).status, 200);

  const inProgress = send(`${url}/webhooks/stripe`, "{}", { "stripe-signature": stripeHeader("{}") });
  while (api.received.length === 0) await new Promise((resolve) => setTimeout(resolve, 10));
  const closed = once(child, "close");
  child.kill("SIGTERM");
  assert.equal((await inProgress).status, 200);
  assert.deepEqual((await closed) as [number, null], [0, null]);
});
