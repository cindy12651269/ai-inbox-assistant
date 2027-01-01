import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { test as base, type BrowserContext, chromium, expect, type Page } from "@playwright/test";

export const WEB = "http://127.0.0.1:3100";
export const API = "http://127.0.0.1:8100";
export const env = {
  API_URL: API,
  WEB_URL: WEB,
  SUPABASE_URL: "http://127.0.0.1:54321",
  SUPABASE_PUBLISHABLE_KEY: "sb_publishable_e2e",
};
/** Made up, and known only to the stand-in (api/tests/e2e_server.py). */
const PASSWORD = "e2e-only-password";

interface Browser {
  context: BrowserContext;
  /** A panel. Playwright cannot click the toolbar, so the panel's page is opened in a tab. */
  panel: () => Promise<Page>;
  restart: () => Promise<void>;
}

/** Chromium with the built extension, in a profile of its own. */
export const test = base.extend<{ browserWithPanel: Browser }, { built: string }>({
  built: [
    // eslint-disable-next-line no-empty-pattern
    async ({}, use) => {
      const folder = mkdtempSync(join(tmpdir(), "ai-inbox-extension-"));
      execFileSync(process.execPath, ["scripts/build.ts", folder], { env });
      await use(folder);
      rmSync(folder, { recursive: true });
    },
    { scope: "worker" },
  ],
  browserWithPanel: async ({ built }, use) => {
    const profile = mkdtempSync(join(tmpdir(), "ai-inbox-profile-"));
    const launch = () =>
      chromium.launchPersistentContext(profile, {
        channel: "chromium", // the full browser: the headless shell loads no extension
        args: [`--disable-extensions-except=${built}`, `--load-extension=${built}`],
        viewport: { width: 320, height: 640 },
      });
    const browser: Browser = {
      context: await launch(),
      panel: async () => {
        const { context } = browser;
        const worker = context.serviceWorkers()[0] ?? (await context.waitForEvent("serviceworker"));
        const page = await context.newPage();
        await page.goto(`chrome-extension://${new URL(worker.url()).host}/panel.html`);
        return page;
      },
      restart: async () => {
        await browser.context.close();
        browser.context = await launch();
      },
    };
    await use(browser);
    await browser.context.close();
    rmSync(profile, { recursive: true, force: true });
  },
});

export async function signIn(page: Page): Promise<void> {
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

/** No axe violation, and nothing wider than the panel. */
export async function expectAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, "scrolls sideways").toBeLessThanOrEqual(0);
}
