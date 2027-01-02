import assert from "node:assert/strict";
import { test } from "node:test";

import { draft, DRAFT_ID, reading } from "./helpers.ts";

test("approve and edit call the web app's endpoints with the version shown, and never send", async (t) => {
  const one = await reading(t, { version: 4 });
  await one.panel.approve();
  assert.match(one.panel.notice, /^Approved\. Nothing has been sent\.$/);
  const two = await reading(t, { version: 7 });
  two.panel.type("Hello, we open at ten.");
  assert.equal(two.panel.canApprove, false); // the text on the screen is not the draft's
  await two.panel.approve();
  assert.deepEqual(two.posts(), []);
  await two.panel.save();
  assert.match(two.panel.notice, /^Edit saved and approved\. Nothing has been sent\.$/);
  assert.deepEqual(
    [...one.posts(), ...two.posts()].map(({ path, body }) => [path, body]),
    [
      [`/drafts/${DRAFT_ID}/approve`, { expected_version: 4, acknowledged_flags: [], via: "extension" }],
      [
        `/drafts/${DRAFT_ID}/edit`,
        { expected_version: 7, acknowledged_flags: [], body: "Hello, we open at ten.", via: "extension" },
      ],
    ],
  );
});

test("only the warnings that were ticked are acknowledged", async (t) => {
  const { panel, plan, posts } = await reading(t, { guardrail_flags: ["price", "refund"], guardrail_reasons: ["A price."] });
  const needed = { status: 422, body: { detail: { error: "acknowledgement_required", flags: ["price", "refund"], reasons: [] } } };
  plan(`POST /drafts/${DRAFT_ID}/approve`, () => needed);
  panel.tick("price", true);
  await panel.approve();
  assert.match(panel.notice, /Tick every warning.*Nothing was saved/);
  assert.equal(panel.open, true);
  panel.tick("refund", true);
  await panel.approve();
  assert.match(panel.notice, /^Approved/);
  assert.deepEqual(posts().map((post) => post.body["acknowledged_flags"]), [["price"], ["price", "refund"]]);
});

test("a warning found on an edited text is shown, and must be ticked", async (t) => {
  const { panel, plan, posts } = await reading(t);
  const detail = { error: "acknowledgement_required", flags: ["refund"], reasons: ["Promises a refund."] };
  plan(`POST /drafts/${DRAFT_ID}/edit`, () => ({ status: 422, body: { detail } }));
  panel.type("We refund you.");
  await panel.save();
  assert.deepEqual([panel.flags, panel.reasons, panel.text], [["refund"], ["Promises a refund."], "We refund you."]);
  panel.tick("refund", true);
  await panel.save();
  assert.deepEqual(posts().at(-1)?.body["acknowledged_flags"], ["refund"]);
});

test("after a conflict the draft is read again, the text is kept and nothing is repeated", async (t) => {
  const { panel, state, plan, posts } = await reading(t, { guardrail_flags: ["price"] });
  panel.type("My own words.");
  panel.tick("price", true);
  plan(`POST /drafts/${DRAFT_ID}/edit`, () => {
    state.draft = draft({ status: "edited", version: 2, body: "Theirs.", guardrail_flags: ["price"] });
    return { status: 409 };
  });
  await panel.save();
  assert.match(panel.notice, /Someone changed this draft.*Your text is kept/);
  assert.deepEqual([panel.conflict, panel.draft?.body, panel.text], [true, "Theirs.", "My own words."]);
  assert.equal(panel.ticked.size, 0); // ticked for another text
  assert.deepEqual([panel.canApprove, panel.canSave], [false, false]);
  await panel.save();
  assert.equal(posts().length, 1);
});

test("a conflict on an untouched draft shows the new one, which needs a new decision", async (t) => {
  const { panel, state, plan, posts } = await reading(t);
  plan(`POST /drafts/${DRAFT_ID}/approve`, () => {
    state.draft = draft({ version: 2, body: "Another reply." });
    return { status: 409 };
  });
  await panel.approve();
  assert.match(panel.notice, /nothing was saved\. This is the current draft/);
  assert.deepEqual([panel.text, panel.conflict], ["Another reply.", false]);
  assert.equal(posts().length, 1);
  await panel.approve();
  assert.equal(posts().at(-1)?.body["expected_version"], 2);
});

test("no answer, or one that cannot be read, is not called a success", async (t) => {
  const { panel, plan } = await reading(t);
  panel.type("My own words.");
  const answers = [() => ({ status: 200, body: { changed: true } }), () => ({ status: 500 })];
  plan(`POST /drafts/${DRAFT_ID}/edit`, ...answers);
  await panel.save();
  assert.match(panel.notice, /may or may not have been saved/);
  await panel.save();
  assert.match(panel.notice, /could not answer/);
  assert.equal(panel.text, "My own words.");
});

test("a double click asks once, and a text with CRLF is not an edit", async (t) => {
  const { panel, posts } = await reading(t, { body: "One\r\nTwo" });
  assert.equal(panel.edited, false);
  await Promise.all([panel.approve(), panel.approve()]);
  assert.equal(posts().length, 1);
});

test("Back asks once before it drops a text", async (t) => {
  const { panel } = await reading(t);
  panel.type("My own words.");
  await panel.list();
  assert.match(panel.notice, /Press Back again/);
  assert.equal(panel.text, "My own words.");
  await panel.list();
  assert.equal(panel.screen, "list");
});

test("an account without an organization is told so, and can sign out", async (t) => {
  const { panel, plan } = await reading(t);
  await panel.signOut();
  plan("GET /drafts", () => ({ status: 403 }));
  await panel.signIn("ana@example.com", "made-up-password-only-for-tests");
  assert.match(panel.notice, /belongs to no organization/);
  assert.equal(panel.screen, "list");
});

test("more drafts are added below", async (t) => {
  const { panel, plan, state } = await reading(t);
  plan("GET /drafts", () => ({ status: 200, body: { items: [draft()], next_cursor: "c+1" } }));
  await panel.list();
  await panel.more();
  assert.equal(panel.rows?.length, 2);
  assert.equal(state.seen.at(-1)?.path, "/drafts?status=pending&cursor=c%2B1");
});
