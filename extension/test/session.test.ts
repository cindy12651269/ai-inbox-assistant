import assert from "node:assert/strict";
import { test } from "node:test";

import { ANA, backend, BEN, DRAFT_ID, PASSWORD, reading } from "./helpers.ts";

test("signing in shows the list, and the password is stored nowhere", async (t) => {
  const { open, store, state } = await backend(t);
  const { panel } = open();
  await panel.sessionIs(null);
  assert.equal(panel.screen, "sign-in");
  await panel.signIn("ana@example.com", PASSWORD);
  assert.equal(panel.screen, "list");
  assert.equal(panel.rows?.[0]?.urgency, "high");
  assert.deepEqual(Object.keys(store.saved ?? {}).sort(), ["access", "kind", "refresh", "until", "user"]);
  assert.ok(!JSON.stringify([store.saved, panel]).includes(PASSWORD));
  assert.equal(state.auth.length, 1);
});

test("a wrong password is refused and leaves nothing", async (t) => {
  const { open, store } = await backend(t);
  const { panel } = open();
  await panel.signIn("ana@example.com", "wrong");
  assert.match(panel.notice, /password is wrong/);
  assert.equal(panel.screen, "sign-in");
  assert.equal(store.saved, null);
});

test("two windows that need a new token share one renewal", async (t) => {
  const { open, state } = await backend(t);
  state.lasts = 30; // less than the minute before the end at which it is renewed
  const [one, two] = [open(), open()];
  await one.session.signIn("ana@example.com", PASSWORD);
  state.lasts = 3600;
  const tokens = await Promise.all([one.session.token(), one.session.token(), two.session.token(), two.session.token()]);
  assert.equal(state.renewals, 1);
  assert.deepEqual(new Set(tokens), new Set(["access-2"]));
});

test("a token the API refuses is renewed once, and the call is made again", async (t) => {
  const { panel, state } = await reading(t);
  state.valid.clear();
  await panel.list();
  assert.equal(panel.screen, "list");
  assert.equal(state.renewals, 1);
});

test("a session that ended keeps the typed text for the same person only", async (t) => {
  for (const user of [ANA, BEN]) {
    const { panel, state, store } = await reading(t);
    panel.type("My own words.");
    state.valid.clear();
    state.refresh = "another";
    await panel.save();
    assert.equal(panel.screen, "sign-in");
    assert.match(panel.notice, /sign-in has ended.*Your text is kept/);
    assert.equal(store.saved?.kind, "ended"); // no token is left
    state.user = user;
    await panel.signIn("someone@example.com", PASSWORD);
    if (user === ANA) {
      assert.equal(panel.screen, "draft");
      assert.equal(panel.text, "My own words.");
    } else {
      assert.equal(panel.screen, "list");
      assert.equal(panel.draft, null);
      assert.equal(panel.text, "");
    }
  }
});

test("an API that refuses every token ends the session instead of asking for ever", async (t) => {
  const { panel, state, store } = await reading(t);
  state.refuseAll = true;
  await panel.list();
  assert.equal(store.saved?.kind, "ended");
  assert.equal(state.renewals, 1);
});

test("no answer from Supabase keeps the session", async (t) => {
  const { panel, state, store, plan } = await reading(t);
  state.valid.clear();
  plan("POST /auth/v1/token", () => ({ status: 503 }));
  await panel.list();
  assert.match(panel.notice, /cannot be reached/);
  assert.equal(store.saved?.kind, "active");
  assert.equal(panel.screen, "draft");
});

test("signing out clears everything, in every window, also while a renewal is on its way", async (t) => {
  const { panel, session, store, state, plan, open } = await reading(t);
  const other = open();
  await other.panel.sessionIs(store.saved);
  await other.panel.read(DRAFT_ID);
  panel.type("My own words.");
  const access = store.saved?.kind === "active" ? store.saved.access : "";
  let answer: () => void = () => undefined;
  plan("POST /auth/v1/token", async () => {
    await new Promise<void>((done) => (answer = done));
    return { status: 200, body: { access_token: "late", refresh_token: "late", expires_in: 3600, user: { id: ANA } } };
  });
  const renewal = assert.rejects(session.token(access), /signed out/);
  while (state.auth.length < 2) await new Promise((done) => setTimeout(done, 5));
  const out = panel.signOut();
  assert.equal(panel.screen, "sign-in");
  await new Promise((done) => setTimeout(done, 20));
  answer();
  await Promise.all([renewal, out]);
  await other.panel.sessionIs(store.saved);
  assert.equal(store.saved, null);
  for (const each of [panel, other.panel]) {
    assert.deepEqual([each.screen, each.draft, each.rows, each.text], ["sign-in", null, null, ""]);
  }
  assert.equal(state.auth.at(-1)?.path, "/auth/v1/logout?scope=local");
});
