import { expect, type Page } from "@playwright/test";

import { API, expectAccessible, signIn, test, WEB } from "./helpers.ts";

type Listener = (command: string, tab: { windowId: number }) => void;
declare const chrome: {
  commands: { onCommand: { addListener(listener: Listener): void }; getAll(): Promise<{ name: string; shortcut: string }[]> };
  tabs: { captureVisibleTab(...how: unknown[]): Promise<string> };
  windows: { getCurrent(): Promise<{ id: number }> };
  runtime: { getManifest(): { permissions: string[] } };
};
declare global {
  var press: () => Promise<void>;
  var picture: string;
  var pictures: number;
}

/** Playwright cannot press a browser shortcut, and only that gives access to the tab. So these two
 * calls of Chrome are stand-ins: the shortcut's event, and the picture, which is a real one of the
 * web app. The rest is the built extension. What is left is in the hand test (README.md). */
async function standIns(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const listeners: Listener[] = [];
    globalThis.pictures = 0;
    chrome.commands.onCommand.addListener = (listener) => listeners.push(listener);
    chrome.tabs.captureVisibleTab = () => {
      globalThis.pictures++;
      return Promise.resolve(globalThis.picture);
    };
    globalThis.press = async () => {
      const { id } = await chrome.windows.getCurrent();
      for (const listener of listeners) listener("capture", { windowId: id });
    };
  });
  await page.reload();
}

test("a picture becomes a task in the web app, by keyboard at 320 pixels", async ({ browserWithPanel }) => {
  const web = await browserWithPanel.context.newPage();
  await web.setViewportSize({ width: 1280, height: 800 });
  await web.goto(`${WEB}/sign-in`);
  await signIn(web);
  await web.getByRole("link", { name: "Tasks" }).click();
  await expect(web.getByRole("heading", { name: "Open tasks" })).toBeVisible();
  const before = await web.getByRole("listitem").filter({ hasText: "about the quote" }).count();
  const picture = `data:image/png;base64,${(await web.screenshot()).toString("base64")}`;

  const panel = await browserWithPanel.panel();
  await standIns(panel);
  await panel.evaluate((url) => void (globalThis.picture = url), picture);
  const sent: string[] = [];
  panel.on("request", (request) => sent.push(`${request.method()} ${request.url().replace(API, "")}`));
  const notice = panel.locator("#notice");
  const press = () => panel.evaluate(() => globalThis.press());
  const pictures = () => panel.evaluate(() => globalThis.pictures);

  await press();
  await expect(notice).toHaveText("No picture was taken. Sign in first.");
  await signIn(panel);
  await expect(panel.getByText("Urgency: ").first()).toBeVisible(); // the list was read
  await expect(panel.locator("#how")).toContainText(/Shift\+Y|⇧⌘Y|No keys are set/);
  expect(await pictures()).toBe(0); // not when the panel opens, and not on signing in

  await press();
  await expect(panel.getByRole("heading", { name: "Picture of the page" })).toBeFocused();
  await expect(notice).toHaveText("Picture taken. It has not left the browser.");
  await expect(panel.getByText("It will be sent to an outside service: vision.example.com.")).toBeVisible();
  const shown = panel.getByRole("img", { name: "The picture that was taken" });
  expect(await shown.evaluate((img: HTMLImageElement) => img.decode().then(() => img.naturalWidth))).toBe(1280);
  await expectAccessible(panel);
  await press();
  await expect(notice).toHaveText(/Finish what is open/);
  expect(await pictures()).toBe(1);
  expect(sent.filter((call) => call.startsWith("POST /screen"))).toEqual([]);

  // Discard, and once more.
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("Tab");
  await expect(panel.getByRole("button", { name: "Discard" })).toBeFocused();
  await panel.keyboard.press("Enter");
  await expect(notice).toHaveText("Discarded. No task was created.");
  await expect(shown).toHaveCount(0);
  await press();
  await expect(panel.getByRole("heading", { name: "Picture of the page" })).toBeFocused();
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("Enter");

  await expect(panel.getByRole("heading", { name: "New task" })).toBeFocused();
  await expect(notice).toHaveText(/Nothing is created yet/);
  await expect(shown).toHaveCount(0);
  const title = panel.getByLabel("Title");
  await expect(title).toHaveValue("Ask <b>Maria</b> about the quote");
  await expect(panel.getByLabel("Urgency")).toHaveValue("high");
  await expectAccessible(panel);
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("End");
  await panel.keyboard.type(" today");
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("u"); // "urgent"
  await expect(panel.getByLabel("Urgency")).toHaveValue("urgent");
  await panel.keyboard.press("Tab");
  await panel.keyboard.press("Enter");
  await expect(panel.getByRole("heading", { name: "Task created" })).toBeFocused();
  await expect(notice).toHaveText("Task created.");
  await expectAccessible(panel);
  expect(sent.filter((call) => call.startsWith("POST") && !call.includes("/auth/"))).toEqual(["POST /screen-summary", "POST /tasks"]);

  const link = panel.getByRole("link", { name: "Open the tasks in the web app" });
  const [opened] = await Promise.all([browserWithPanel.context.waitForEvent("page"), link.click()]);
  const task = opened.getByRole("listitem").filter({ hasText: "Ask <b>Maria</b> about the quote today" });
  await expect(task).toHaveCount(before + 1);
  await expect(task.first()).toContainText("Urgency: urgent · todo");
  await opened.goto(`${WEB}/audit`);
  const call = opened.getByRole("listitem").filter({ hasText: "llm.call" }).first();
  await expect(call).toContainText("e2e-vision");
  await expect(opened.getByText("Maria")).toHaveCount(0);
});

test("without the shortcut there is no access to a page", async ({ browserWithPanel }) => {
  const web = await browserWithPanel.context.newPage();
  await web.goto(`${WEB}/sign-in`);
  const panel = await browserWithPanel.panel();
  await web.bringToFront();
  const answer = await panel.evaluate(async () => ({
    error: await chrome.tabs.captureVisibleTab({ format: "png" }).then(() => "", String),
    commands: (await chrome.commands.getAll()).map(({ name }) => name),
    permissions: chrome.runtime.getManifest().permissions,
  }));
  expect(answer.error).toMatch(/activeTab/);
  expect(answer.commands).toEqual(["_execute_action", "capture"]); // the first is Chrome's own, and has no keys
  expect(answer.permissions).toEqual(["sidePanel", "storage", "activeTab"]);
});
