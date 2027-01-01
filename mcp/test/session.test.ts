import assert from "node:assert/strict";
import { chmod, readdir, readFile, rename, stat, symlink, utimes, writeFile } from "node:fs/promises";
import { basename, dirname } from "node:path";
import { PassThrough } from "node:stream";
import { test } from "node:test";

import { Session, signIn } from "../src/auth.ts";
import { ConfigError, loadConfig } from "../src/config.ts";
import { SessionError } from "../src/errors.ts";
import { login } from "../src/login.ts";
import { TokenStore } from "../src/store.ts";
import { connect, env, fakeApi, fakeAuth, home, PASSWORD, signedIn } from "./helpers.ts";

const reason = (expected: string) => (error: unknown) => error instanceof SessionError && error.reason === expected;
const saved = (file: string) => readFile(file, "utf8");

test("signing in keeps only the refresh token, in a file of mode 0600 in a folder of mode 0700", async (t) => {
  const auth = await fakeAuth(t);
  const folder = await home(t);
  const config = loadConfig(env("http://localhost:8000", auth.url), folder);
  assert.ok(config.sessionFile.startsWith(folder));
  await signIn(config, "jo@example.com", PASSWORD);
  assert.equal(await saved(config.sessionFile), "refresh-1");
  assert.equal((await stat(config.sessionFile)).mode & 0o777, 0o600);
  assert.equal((await stat(dirname(config.sessionFile))).mode & 0o777, 0o700);
  assert.deepEqual(await readdir(dirname(config.sessionFile)), [basename(config.sessionFile)]);
  await assert.rejects(signIn(config, "jo@example.com", "wrong"), reason("refused"));
  assert.equal(await saved(config.sessionFile), "refresh-1");
});

test("login never shows or returns the password", async (t) => {
  const auth = await fakeAuth(t);
  const config = loadConfig(env("http://localhost:8000", auth.url), await home(t));
  const raw: boolean[] = [];
  const input = Object.assign(new PassThrough(), { setRawMode: (on: boolean) => raw.push(on) });
  const output = new PassThrough();
  const done = login(config, { input: input as unknown as NodeJS.ReadStream, output });
  input.write(`jo@example.comm\u007f\r${PASSWORD}x\u007f\r`);
  await done;
  const shown = String(output.read());
  assert.ok(shown.includes("jo@example.com") && shown.includes("Signed in"));
  assert.ok(!shown.includes(PASSWORD.slice(0, 4)) && !shown.includes("*") && !shown.includes("refresh-"));
  assert.deepEqual(raw, [true, false]);
  assert.deepEqual(auth.state.seen[0]?.body, { email: "jo@example.com", password: PASSWORD });
});

test("one renewal serves calls at the same moment, and the next waits for the token to end", async (t) => {
  const { auth, config } = await signedIn(t);
  const session = new Session(config);
  assert.deepEqual(await Promise.all([session.token(), session.token()]), ["access-1", "access-1"]);
  assert.equal(await session.token(), "access-1");
  assert.equal(await saved(config.sessionFile), "refresh-1");
  session.forget("access-0"); // an older one: nothing to forget
  assert.equal(await session.token(), "access-1");
  session.forget("access-1");
  assert.equal(await session.token(), "access-2");
  auth.state.lifetime = 30; // within the margin: used once, never kept
  session.forget("access-2");
  assert.deepEqual([await session.token(), await session.token()], ["access-3", "access-4"]);
  assert.equal(await saved(config.sessionFile), "refresh-4");
});

test("many sessions on one file never use a refresh token twice", async (t) => {
  const { auth, config } = await signedIn(t);
  auth.state.delayMs = 5;
  const tokens = await Promise.all(Array.from({ length: 12 }, () => new Session(config).token()));
  assert.equal(new Set(tokens).size, 12);
  assert.equal(auth.state.renewals, 12);
  assert.equal(await saved(config.sessionFile), "refresh-12");
});

test("an ended session, no session and a service that is down are told apart", async (t) => {
  const { auth, config } = await signedIn(t);
  auth.state.refresh = "ended elsewhere";
  await assert.rejects(new Session(config).token(), reason("login"));
  for (const status of [429, 500]) {
    auth.state.status = status;
    await assert.rejects(new Session(config).token(), reason("unavailable"));
    assert.equal(await saved(config.sessionFile), "refresh-0"); // kept for later
  }
  const nobody = { ...config, sessionFile: `${config.sessionFile}-other` };
  await assert.rejects(new Session(nobody).token(), reason("login"));
});

test("a file that others can read, or a link, is not used", async (t) => {
  const { auth, config } = await signedIn(t);
  await chmod(config.sessionFile, 0o644);
  await assert.rejects(new Session(config).token(), reason("unsafe"));
  await chmod(config.sessionFile, 0o600);
  await rename(config.sessionFile, `${config.sessionFile}-moved`);
  await symlink(`${config.sessionFile}-moved`, config.sessionFile);
  await assert.rejects(new Session(config).token(), reason("unsafe"));
  assert.equal(auth.state.seen.length, 0);
});

test("a lock left by a crash is taken over, and a live one is waited for", async (t) => {
  const { config } = await signedIn(t);
  const store = new TokenStore(config.sessionFile, 200);
  const lock = `${config.sessionFile}.lock`;
  await writeFile(lock, "someone else");
  const started = Date.now();
  await store.locked(() => Promise.resolve());
  assert.ok(Date.now() - started >= 150);
  await writeFile(lock, "crashed");
  await utimes(lock, 0, 0);
  const again = Date.now();
  assert.equal(await store.locked(() => Promise.resolve("done")), "done");
  assert.ok(Date.now() - again < 150);
  await store.locked(async () => {
    await rename(lock, `${lock}-old`);
    await writeFile(lock, "taken over");
  });
  assert.equal(await saved(lock), "taken over"); // not ours any more: left alone
});

test("if the lock was lost, the token the other process wrote is used", async (t) => {
  const { auth, config } = await signedIn(t);
  class Raced extends TokenStore {
    #reads = 0;
    override async read() {
      this.#reads += 1;
      return this.#reads === 1 ? "used by the other" : super.read();
    }
  }
  assert.equal(await new Session(config, new Raced(config.sessionFile)).token(), "access-1");
  assert.equal(auth.state.renewals, 1);
});

test("a token the API refuses is renewed once, and then the person must sign in", async (t) => {
  const api = await fakeApi(t);
  let refusals = 1;
  api.state.override = ({ path }) =>
    refusals-- > 0 ? { status: 401 } : path.startsWith("/messages") ? { status: 200, body: { items: [], next_cursor: null } } : null;
  const { call, auth } = await connect(t, api);
  assert.equal((await call("search_inbox")).failed, false);
  assert.deepEqual(api.state.seen.map((s) => s.authorization), ["Bearer access-1", "Bearer access-2"]);
  refusals = 2;
  const { text, failed } = await call("search_inbox");
  assert.equal(failed, true);
  assert.match(text, /Run "login" again/);
  auth.state.status = 400;
  const ended = await call("search_inbox");
  assert.match(ended.text, /Run "login" again/);
  assert.doesNotMatch(text + ended.text, /access-|refresh-|secret-detail/);
});

test("unsafe settings are refused without quoting them", () => {
  const good = env("http://localhost:8000", "https://ref.supabase.co");
  assert.equal(loadConfig(good, "/home/x").apiUrl, "http://localhost:8000");
  const files = ["https://a.supabase.co", "https://b.supabase.co"].map((url) => loadConfig({ ...good, SUPABASE_URL: url }, "/h").sessionFile);
  assert.notEqual(files[0], files[1]);
  const service = `x.${Buffer.from('{"role":"service_role"}').toString("base64url")}.hidden`;
  const bad = [
    { API_URL: undefined },
    { API_URL: "http://api.example.com/hidden" },
    { API_URL: "http://hidden.example.com" },
    { SUPABASE_URL: "http://hidden.supabase.co" },
    { WEB_URL: "https://user:hidden@example.com" },
    { SUPABASE_PUBLISHABLE_KEY: "" },
    { SUPABASE_PUBLISHABLE_KEY: "sb_secret_hidden" },
    { SUPABASE_PUBLISHABLE_KEY: service },
  ];
  for (const change of bad) {
    assert.throws(
      () => loadConfig({ ...good, ...change }, "/home/x"),
      (error: unknown) => error instanceof ConfigError && !error.message.includes("hidden"),
      JSON.stringify(Object.keys(change)),
    );
  }
});
