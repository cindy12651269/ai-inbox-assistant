// The program itself, as a client starts it: what it writes, and two of them at once.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { text } from "node:stream/consumers";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { loadConfig } from "../src/config.ts";
import { TokenStore } from "../src/store.ts";
import { env, fakeApi, fakeAuth, home, WEB } from "./helpers.ts";

const MAIN = fileURLToPath(new URL("../src/main.ts", import.meta.url));

/** Runs it on `lines` until each request has its answer, then closes stdin. */
async function run(settings: Record<string, string>, lines: object[], args: string[] = []) {
  const child = spawn(process.execPath, [MAIN, ...args], { env: { PATH: process.env["PATH"] ?? "", ...settings } });
  const errors = text(child.stderr);
  const requests = lines.filter((line) => "id" in line).length;
  let out = "";
  child.stdout.setEncoding("utf8").on("data", (part: string) => {
    out += part;
    if (out.split("\n").length > requests) child.stdin.end();
  });
  for (const line of lines) child.stdin.write(`${JSON.stringify(line)}\n`);
  if (requests === 0) child.stdin.end();
  const code = await new Promise<number | null>((done) => child.on("close", done));
  return { code, out, err: await errors };
}

const rpc = (id: number, method: string, params: object) => ({ jsonrpc: "2.0", id, method, params });
const SESSION = [
  rpc(1, "initialize", { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "t", version: "0" } }),
  { jsonrpc: "2.0", method: "notifications/initialized" },
  rpc(2, "tools/call", { name: "search_inbox", arguments: { query: "maria@example.com" } }),
];

test("two processes at once: both answer, stdout is only protocol, and no secret is written", { timeout: 30_000 }, async (t) => {
  const auth = await fakeAuth(t);
  auth.state.delayMs = 100;
  const api = await fakeApi(t);
  api.state.override = () => ({ status: 200, body: { items: [], next_cursor: null } });
  const HOME = await home(t);
  const settings = { ...env(api.url, auth.url), HOME };
  const { sessionFile } = loadConfig(settings, HOME);
  await new TokenStore(sessionFile).write("refresh-0");

  const ended = await Promise.all([run(settings, SESSION), run(settings, SESSION)]);
  for (const { code, out, err } of ended) {
    assert.equal(code, 0, err);
    const messages = out.trim().split("\n").map((line) => JSON.parse(line) as { jsonrpc: string; id: number; result: { isError?: boolean } });
    assert.deepEqual(messages.map((m) => [m.jsonrpc, m.id]), [["2.0", 1], ["2.0", 2]]);
    assert.ok(!messages[1]?.result.isError);
    assert.doesNotMatch(out + err, /access-|refresh-|sb_publishable/);
    assert.doesNotMatch(err, /maria/);
  }
  assert.equal(auth.state.renewals, 2);
  assert.equal(await readFile(sessionFile, "utf8"), "refresh-2");
});

test("it does not start with wrong settings or arguments, and login needs a terminal", async (t) => {
  const settings = { ...env("http://127.0.0.1:9", "http://127.0.0.1:9"), HOME: await home(t) };
  const cases: [Record<string, string>, string[], RegExp][] = [
    [{ ...settings, API_URL: "" }, [], /API_URL must be/],
    [settings, ["login"], /needs a terminal/],
    [settings, ["login", "jo@example.com"], /usage/],
    [settings, ["serve"], /usage/],
  ];
  const results = await Promise.all(cases.map(([given, args]) => run(given, [], args)));
  results.forEach(({ code, out, err }, i) => {
    assert.equal(code, 1);
    assert.equal(out, "");
    assert.match(err, cases[i]?.[2] ?? /x/);
  });
  assert.equal(WEB, settings.WEB_URL);
});
