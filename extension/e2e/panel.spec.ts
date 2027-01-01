import { mkdirSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { expect, type Page } from "@playwright/test";

import { API, env, expectAccessible, signIn, test, WEB } from "./helpers.ts";

declare const chrome: {
  sidePanel: { getPanelBehavior(): Promise<{ openPanelOnActionClick: boolean }> };
  storage: Record<"local" | "session", { get(key: null): Promise<Record<string, unknown>> }>;
};

/** With GIF_FRAMES=<folder>, each step is also a picture of both pages (README.md). */
const frames = process.env["GIF_FRAMES"];
let step = 0;
async function picture(web: Page, panel: Page, times = 1) {
  if (frames === undefined) return;
  mkdirSync(frames, { recursive: true });
  for (let i = 0; i < times; i++) {
    const name = `${String(step++).padStart(3, "0")}.png`;
    await web.screenshot({ path: join(frames, `web-${name}`) });
    await panel.screenshot({ path: join(frames, `panel-${name}`) });
  }
}

test("approving and editing in the extension show in the web app and in its audit log", async ({ browserWithPanel }) => {
  const web = await browserWithPanel.context.newPage();
  await web.setViewportSize({ width: 760, height: 640 });
  await web.goto(`${WEB}/sign-in`);
  await signIn(web);
  await web.getByRole("link", { name: "Quote for office cleaning" }).click();
  await web.getByRole("link", { name: "Review the draft" }).click();
  await expect(web.getByText("Draft pending")).toBeVisible();

  const panel = await browserWithPanel.panel();
  await expect(panel.getByRole("heading", { name: "Sign in" })).toBeFocused();
  await expectAccessible(panel);
  await picture(web, panel, 2);
  await signIn(panel);
  await expect(panel.getByRole("heading", { name: "Pending drafts" })).toBeVisible();
  const row = panel.getByRole("button", { name: "Quote for office cleaning" });
  await expect(row).toContainText("Urgency: normal");
  await expectAccessible(panel);
  await picture(web, panel, 2);

  await row.click();
  await expect(panel.getByText("Draft pending")).toBeVisible();
  await expect(panel.getByText(/^To: \S+@\S+/)).toBeVisible();
  await expect(panel.getByRole("heading", { name: "Cited passages" })).toBeVisible();
  await expect(panel.getByText("Approving does not send.")).toBeVisible();
  const address = (await panel.getByRole("link", { name: "Open this draft in the web app" }).getAttribute("href")) ?? "";
  expect(address).toBe(web.url());
  await expect(panel.getByRole("button", { name: /^(send|reject|cancel)/i })).toHaveCount(0);
  await expectAccessible(panel);
  await picture(web, panel, 2);

  // The warnings of the draft, one by one.
  const approve = panel.getByRole("button", { name: "Approve as it is" });
  await approve.click();
  await expect(panel.getByRole("status").first()).toHaveText(/Tick every warning/);
  await picture(web, panel, 2);
  for (const box of await panel.getByRole("checkbox").all()) {
    await box.check();
    await picture(web, panel);
  }
  await approve.click();
  await expect(panel.getByRole("status").first()).toHaveText("Approved. Nothing has been sent.");
  await expect(panel.getByText("Draft approved")).toBeVisible();
  await expectAccessible(panel);
  await picture(web, panel, 2);
  await web.reload();
  await expect(web.getByText("Draft approved")).toBeVisible();
  await picture(web, panel, 3);

  await panel.getByRole("button", { name: "Back" }).click();
  await expect(panel.getByRole("heading", { name: "Pending drafts" })).toBeVisible();
  await expect(row).toHaveCount(0);
  await panel.getByRole("button", { name: "Request for pricing - 50 chairs" }).click();
  await panel.getByLabel("Reply", { exact: true }).fill("Thank you, we will call you on Monday.");
  await expect(approve).toBeDisabled();
  const save = panel.getByRole("button", { name: "Save edit and approve" });
  await save.click();
  await expect(panel.getByRole("status").first()).toHaveText(/Tick every warning/);
  await expect(panel.getByLabel("Reply", { exact: true })).toHaveValue("Thank you, we will call you on Monday.");
  for (const box of await panel.getByRole("checkbox").all()) await box.check();
  await save.click();
  await expect(panel.getByRole("status").first()).toHaveText("Edit saved and approved. Nothing has been sent.");

  const link = panel.getByRole("link", { name: "Open this draft in the web app" });
  const [opened] = await Promise.all([browserWithPanel.context.waitForEvent("page"), link.click()]);
  await expect(opened.getByText("Thank you, we will call you on Monday.").first()).toBeVisible();
  await opened.goto(`${WEB}/audit`);
  for (const action of ["draft.edit", "draft.approve"]) {
    const entry = opened.getByRole("listitem").filter({ hasText: action }).first();
    await expect(entry).toContainText("via: extension");
  }
});

test("the sign-in lasts as long as the browser, and ends in every window at once", async ({ browserWithPanel }) => {
  const one = await browserWithPanel.panel();
  await signIn(one);
  await expect(one.getByRole("heading", { name: "Pending drafts" })).toBeVisible();
  const two = await browserWithPanel.panel();
  await expect(two.getByRole("heading", { name: "Pending drafts" })).toBeVisible();

  const stored = await two.evaluate(async () => ({
    session: Object.keys(await chrome.storage.session.get(null)),
    local: Object.keys(await chrome.storage.local.get(null)),
    page: localStorage.length + sessionStorage.length,
    button: (await chrome.sidePanel.getPanelBehavior()).openPanelOnActionClick,
  }));
  expect(stored).toEqual({ session: ["session"], local: [], page: 0, button: true });

  await two.getByRole("button", { name: "Sign out" }).click();
  await expect(one.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect(await one.evaluate(() => chrome.storage.session.get(null))).toEqual({});

  await signIn(one);
  await expect(two.getByRole("heading", { name: "Pending drafts" })).toBeVisible();
  await browserWithPanel.restart();
  const later = await browserWithPanel.panel();
  await expect(later.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("the API lets no other website read it", async ({ browserWithPanel, request }) => {
  const origin = "https://website.example.com";
  const answer = await request.get(`${API}/health`, { headers: { origin } });
  expect(answer.status()).toBe(200);
  expect(Object.keys(answer.headers()).filter((name) => name.startsWith("access-control"))).toEqual([]);
  // The extension gets through because of its host permission, and a web page does not.
  const page = await browserWithPanel.context.newPage();
  const website = createServer((_, response) => response.end("A website"));
  await new Promise<void>((done) => website.listen(0, "127.0.0.1", done));
  await page.goto(`http://127.0.0.1:${(website.address() as AddressInfo).port}/`);
  const canRead = (mode: RequestMode) =>
    page.evaluate(([to, how]) => fetch(to, { mode: how }).then(() => true, () => false), [`${API}/health`, mode] as const);
  expect(await canRead("no-cors")).toBe(true); // it is reached, so what fails below is CORS
  expect(await canRead("cors")).toBe(false);
  website.closeAllConnections();
  website.close();
});

const DRAFT = {
  id: "0b0e1a52-5c1e-4c7c-9d7e-1f5a3c9b7d10",
  status: "pending",
  version: 1,
  body: "Dear\u200b customer",
  original_body: "Dear\u200b customer",
  category: "<i>other</i>",
  urgency: "high",
  guardrail_flags: ["<u>price</u>"],
  guardrail_reasons: ["<script>document.title = 'owned'</script>"],
  cited_passages: [{ id: null, source: "<b>source</b>", text: "<img src=x onerror=alert(1)>" }],
  reply_subject: "Re: <h2>subject</h2>",
  message: {
    sender: "\u202emoc.elpmaxe@live <a href='//evil.example.com'>",
    subject: "x".repeat(300),
    body: "<img src=x onerror=\"document.title='owned'\"><form action='//evil.example.com'><button>Send</button></form>",
    received_at: "<b>now</b>",
  },
};

test("hostile text stays text, and everything works by keyboard at 320 pixels", async ({ browserWithPanel }) => {
  const { context } = browserWithPanel;
  let tries = 0;
  await context.route(`${API}/drafts**`, async (route) => {
    const url = route.request().url();
    if (url.includes("?")) return route.fulfill({ json: { items: [{ ...DRAFT, subject: "<b>Hello</b>\u200b" }], next_cursor: null } });
    if (route.request().method() === "GET") return route.fulfill({ json: DRAFT });
    tries++;
    if (tries === 1) return route.fulfill({ status: 422, json: { detail: { error: "acknowledgement_required", flags: [], reasons: [] } } });
    return route.fulfill({ json: { changed: true, draft: { ...DRAFT, status: "approved", version: 2 } } });
  });
  const panel = await browserWithPanel.panel();
  const requests: string[] = [];
  panel.on("request", (request) => requests.push(new URL(request.url()).origin));
  await panel.keyboard.press("Tab");
  await panel.keyboard.type("owner@example.com");
  await panel.keyboard.press("Tab");
  await panel.keyboard.type("e2e-only-password");
  await panel.keyboard.press("Enter");

  await expect(panel.getByRole("heading", { name: "Pending drafts" })).toBeFocused();
  await expect(panel.getByRole("button", { name: "<b>Hello</b>\\u{200b}" })).toBeVisible();
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("Enter");

  await expect(panel.getByRole("heading", { level: 1 })).toBeFocused();
  await expect(panel.getByRole("heading", { level: 1 })).toHaveText("Re: <h2>subject</h2>");
  await expect(panel.locator(".to")).toContainText("\\u{202e}moc.elpmaxe@live <a href=");
  await expect(panel.locator("#email-body")).toHaveText(DRAFT.message.body);
  await expect(panel.locator("#hidden")).toContainText("Dear\\u{200b} customer");
  await expect(panel.locator("main :is(img, script, form, b, i, u), main button:text-is('Send')")).toHaveCount(0);
  await expectAccessible(panel);

  const approve = panel.getByRole("button", { name: "Approve as it is" });
  const box = panel.getByRole("checkbox");
  for (const [name, target] of [["box", box], ["approve", approve]] as const) {
    for (let i = 0; i < 10 && !(await target.evaluate((e) => e === document.activeElement)); i++) await panel.keyboard.press("Tab");
    await expect(target, name).toBeFocused();
    await panel.keyboard.press("Space");
  }
  await expect(panel.getByRole("status").first()).toHaveText(/Tick every warning/);
  await expect(box).toBeChecked();
  await expect(approve).toBeFocused(); // the place is kept, so it can be tried again
  await panel.keyboard.press("Enter");
  await expect(panel.getByRole("status").first()).toHaveText("Approved. Nothing has been sent.");
  await expect(panel.locator("#notice")).toBeFocused();
  await expect(panel).toHaveTitle("AI Inbox Assistant: drafts");
  expect([...new Set(requests)].sort()).toEqual([API, env.SUPABASE_URL].sort());
});
