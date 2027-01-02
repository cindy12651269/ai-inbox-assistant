import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { test, type TestContext } from "node:test";

import { MAX_PICTURE_BYTES, onShortcut, pictureFile, shortcut } from "../src/screen.ts";
import { backend, BEN, PASSWORD, PROPOSAL, reading } from "./helpers.ts";

const BYTES = Buffer.from("\x89PNG\r\n\x1a\n made up", "latin1");
const PICTURE = `data:image/png;base64,${BYTES.toString("base64")}`;
const take = () => Promise.resolve(PICTURE);

/** Signed in, with a picture on the screen. */
async function taken(t: TestContext) {
  const fake = await reading(t);
  await fake.panel.takePicture(take);
  return fake;
}
/** Signed in, with the proposed task on the screen. */
async function proposed(t: TestContext) {
  const fake = await taken(t);
  await fake.panel.summarize();
  return fake;
}
/** An answer that comes when `go` is called. */
function held<T>(answer: T) {
  let go = () => {};
  let arrived = () => {};
  const asked = new Promise<void>((done) => (arrived = done));
  const wait = new Promise<void>((done) => (go = done));
  return { asked, go: () => { go(); }, answer: async () => { arrived(); await wait; return answer; } };
}

test("only the shortcut takes a picture, in its own window", async () => {
  const folder = join(import.meta.dirname, "../src");
  const names = (await readdir(folder)).filter((name) => !name.endsWith(".d.ts"));
  const files = await Promise.all(names.map(async (name) => ({ name, text: await readFile(join(folder, name), "utf8") })));
  const count = (word: RegExp) => files.flatMap(({ name, text }) => [...text.matchAll(word)].map(() => name));
  assert.deepEqual(count(/captureVisibleTab/g), ["screen.ts"]);
  assert.deepEqual(count(/onShortcut\(/g).sort(), ["panel.ts", "screen.ts"]); // used once, defined once
  assert.deepEqual(count(/takePicture\(/g).sort(), ["model.ts", "panel.ts"]);
  assert.deepEqual(count(/setInterval|setTimeout|requestAnimationFrame|chrome\.alarms|tabCapture|desktopCapture|getDisplayMedia/g), []);

  type Listener = (command: string, tab?: { windowId: number }) => void;
  const listeners: Listener[] = [];
  const pictures: unknown[] = [];
  const fake = {
    commands: {
      getAll: () => Promise.resolve([{ name: "other", shortcut: "X" }, { name: "capture", shortcut: "Ctrl+Shift+Y" }]),
      onCommand: { addListener: (listener: Listener) => listeners.push(listener) },
    },
    tabs: { captureVisibleTab: (...how: unknown[]) => (pictures.push(how), take()) },
  };
  Object.assign(globalThis, { chrome: fake });
  const presses: (() => Promise<string>)[] = [];
  onShortcut(7, (now) => presses.push(now));
  assert.equal(await shortcut(), "Ctrl+Shift+Y");
  const press = listeners[0] ?? assert.fail();
  press("other", { windowId: 7 });
  press("capture", { windowId: 8 });
  press("capture");
  assert.equal(presses.length, 0);
  press("capture", { windowId: 7 });
  assert.deepEqual([presses.length, pictures], [1, []]); // the panel decides first
  await presses[0]?.();
  assert.deepEqual(pictures, [[7, { format: "png" }]]);
});

test("the picture is shown with who will read it, and is sent only when the person says so", async (t) => {
  const { panel, posts, state } = await taken(t);
  assert.ok(panel.capture?.stage === "picture");
  assert.deepEqual([panel.capture.picture, panel.capture.readBy], [PICTURE, { kind: "outside", name: "OpenAI" }]);
  assert.match(panel.notice, /not left the browser/);
  assert.deepEqual(posts(), []);
  await panel.summarize();
  const [sent, ...more] = posts();
  assert.deepEqual([sent?.path, sent?.file, more], ["/screen-summary", { type: "image/png", bytes: BYTES }, []]);
  assert.match(sent?.authorization ?? "", /^Bearer access-/);
  assert.deepEqual(panel.capture, { stage: "task", task: PROPOSAL }); // the picture is gone
  assert.equal(state.seen.some((seen) => seen.path === "/tasks"), false);
});

test("the person can change both fields, and a second press creates no second task", async (t) => {
  const { panel, posts } = await proposed(t);
  assert.ok(panel.capture?.stage === "task");
  Object.assign(panel.capture.task, { title: "Write to the supplier", urgency: "low" });
  await Promise.all([panel.createTask(), panel.createTask()]);
  await panel.createTask();
  const tasks = posts().filter((post) => post.path === "/tasks");
  assert.deepEqual(tasks.map((post) => post.body), [{ kind: "todo", title: "Write to the supplier", urgency: "low" }]);
  assert.deepEqual(panel.capture as unknown, { stage: "created" });
});

test("a task that may exist already is not asked for again", async (t) => {
  for (const status of [200, 500]) {
    const { panel, plan, posts } = await proposed(t);
    plan("POST /tasks", () => ({ status }));
    await panel.createTask();
    assert.match(panel.notice, /may or may not have been created/);
    assert.deepEqual(panel.capture, { stage: "unsure", task: PROPOSAL });
    await panel.createTask();
    assert.equal(posts().filter((post) => post.path === "/tasks").length, 1);
  }
});

test("a refused task can be corrected, and a blank title is not sent", async (t) => {
  const { panel, plan, posts } = await proposed(t);
  plan("POST /tasks", () => ({ status: 422 }));
  await panel.createTask();
  assert.match(panel.notice, /No task was created/);
  assert.ok(panel.capture?.stage === "task");
  panel.capture.task.title = "  ";
  await panel.createTask();
  assert.equal(posts().filter((post) => post.path === "/tasks").length, 1);
});

test("one picture at a time, and none without a sign-in", async (t) => {
  const fake = await backend(t);
  const { panel } = fake.open();
  let pictures = 0;
  const counted = () => (pictures++, take());
  await panel.takePicture(counted);
  assert.match(panel.notice, /Sign in first/);
  await panel.signIn("ana@example.com", PASSWORD);
  await Promise.all([panel.takePicture(counted), panel.takePicture(counted)]);
  await panel.takePicture(counted);
  assert.match(panel.notice, /Finish what is open/);
  await panel.summarize();
  await panel.takePicture(counted);
  assert.equal(pictures, 1);
  await panel.createTask();
  await panel.takePicture(counted); // the last one is done
  assert.equal(pictures, 2);
});

test("discard drops the picture, also while the model reads it, and a late answer is ignored", async (t) => {
  const one = await taken(t);
  one.panel.discard();
  assert.deepEqual([one.panel.capture, one.posts()], [null, []]);
  const two = await taken(t);
  const slow = held({ status: 200, body: PROPOSAL });
  two.plan("POST /screen-summary", slow.answer);
  assert.ok(two.panel.capture?.stage === "picture");
  const { signal } = two.panel.capture.stop;
  const asked = two.panel.summarize();
  await slow.asked;
  two.panel.discard();
  assert.equal(signal.aborted, true);
  slow.go();
  await asked;
  assert.deepEqual([two.panel.capture, two.panel.busy], [null, false]);
  assert.match(two.panel.notice, /^Discarded/);
});

test("the picture goes on sign-out, when the sign-in ends and when another person signs in", async (t) => {
  const out = await taken(t);
  await out.panel.signOut();
  assert.equal(out.panel.capture, null);
  const ended = await taken(t);
  ended.state.refuseAll = true;
  await ended.panel.summarize();
  assert.deepEqual([ended.panel.screen, ended.panel.capture], ["sign-in", null]);
  const other = await taken(t);
  await other.panel.sessionIs({ kind: "active", user: BEN, access: "a", refresh: "r", until: 0 });
  assert.equal(other.panel.capture, null);
});

test("the picture is never in storage", async (t) => {
  const { store, panel } = await taken(t);
  await panel.summarize();
  assert.equal(JSON.stringify(store.saved).includes("image"), false);
});

test("without a model, or when Chrome refuses, it says why and keeps nothing", async (t) => {
  const { panel, plan, posts } = await reading(t);
  plan("GET /screen-summary", () => ({ status: 200, body: { read_by: null } }), () => ({ status: 500 }), () => ({ status: 200, body: { read_by: { kind: "x" } } }));
  await panel.takePicture(take);
  assert.match(panel.notice, /no model that reads pictures/);
  for (let i = 0; i < 2; i++) {
    await panel.takePicture(take);
    assert.match(panel.notice, /could not answer.*dropped/);
  }
  await panel.takePicture(() => Promise.reject(new Error("no access")));
  assert.match(panel.notice, /does not allow/);
  await panel.takePicture(() => Promise.resolve("data:image/jpeg;base64,AAAA"));
  assert.match(panel.notice, /too large/);
  assert.deepEqual([panel.capture, posts()], [null, []]);
});

test("a failed reading creates nothing and can be tried again", async (t) => {
  const { panel, plan } = await taken(t);
  const bad = [413, 422, 502, 503, 504].map((status) => () => ({ status }));
  plan("POST /screen-summary", ...bad, () => ({ status: 200, body: { title: "x", urgency: "now" } }));
  for (let i = 0; i < 6; i++) {
    await panel.summarize();
    assert.match(panel.notice, /No task was created/);
    assert.equal(panel.capture?.stage, "picture");
  }
  await panel.summarize();
  assert.equal(panel.capture?.stage, "task");
});

test("a text that was typed is still there after a picture", async (t) => {
  const { panel } = await reading(t);
  panel.type("My own words.");
  await panel.takePicture(take);
  await panel.summarize();
  await panel.createTask();
  panel.discard();
  assert.deepEqual([panel.screen, panel.text, panel.capture], ["draft", "My own words.", null]);
});

test("hidden characters in a title are made visible, and it stays one line within the limit", async (t) => {
  const { panel, plan } = await taken(t);
  plan("POST /screen-summary", () => ({ status: 200, body: { title: `a\u200b\n${"b".repeat(300)}`, urgency: "low" } }));
  await panel.summarize();
  assert.ok(panel.capture?.stage === "task");
  assert.match(panel.capture.task.title, /^a\\u\{200b\} b+$/);
  assert.equal(panel.capture.task.title.length, 200);
});

test("a picture over the limit is not sent", () => {
  const url = (bytes: number) => `data:image/png;base64,${Buffer.alloc(bytes).toString("base64")}`;
  assert.equal(pictureFile(url(MAX_PICTURE_BYTES))?.size, MAX_PICTURE_BYTES);
  assert.equal(pictureFile(url(MAX_PICTURE_BYTES + 1)), null);
});
