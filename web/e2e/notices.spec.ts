import { expect, type Page, test } from "@playwright/test";
import { expectAccessible, lastLink, OWNER, REVIEWER, signIn } from "./helpers";

const NARROW = { width: 320, height: 640 };
const asked = (page: Page) =>
  page.getByRole("status").filter({ hasText: "If an account has this address" });

async function askForLink(page: Page, email: string) {
  await page.getByLabel("Email").fill(email);
  await page.getByRole("button", { name: "Email me a link" }).click();
  await expect(asked(page)).toBeVisible();
}

test("a link by email signs in, by keyboard, at 320 px, and works once", async ({ page }) => {
  await page.setViewportSize(NARROW);
  await page.goto("/sign-in?next=%2Fusage");
  await expectAccessible(page);
  await page.getByLabel("Email").focus();
  await page.keyboard.type(OWNER);
  for (let i = 0; i < 3; i++) await page.keyboard.press("Tab"); // password, sign in, link
  await expect(page.getByRole("button", { name: "Email me a link" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(asked(page)).toBeVisible();
  await expectAccessible(page);

  const link = (await lastLink(OWNER))!;
  await page.goto(link);
  await expect(page).toHaveURL("/usage");
  await expect(page.getByText("Local test org · owner")).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).click();
  await page.goto(link);
  await expect(page).toHaveURL("/sign-in?error=link");
  await expect(page.getByRole("alert").filter({ hasText: "works once" })).toBeVisible();
  await expectAccessible(page);
});

test("an unknown address gets the same answer, no link and no account", async ({
  page,
  context,
}) => {
  const names = async () =>
    (await context.cookies()).map((c) => c.name.replace(/-flow-[\w-]+?-code/, "-flow-X-code")).sort();
  await page.goto("/sign-in");
  await askForLink(page, REVIEWER);
  const known = [await asked(page).textContent(), await names()];
  await context.clearCookies();
  await page.goto("/sign-in");
  await askForLink(page, "nobody@example.com");
  expect([await asked(page).textContent(), await names()]).toEqual(known);
  expect(await lastLink("nobody@example.com")).toBeNull();
});

test("a link opened in another browser does not sign in", async ({ page, browser }) => {
  await page.goto("/sign-in");
  await askForLink(page, REVIEWER);
  const other = await browser.newContext();
  const elsewhere = await other.newPage();
  await elsewhere.goto((await lastLink(REVIEWER))!);
  await expect(elsewhere).toHaveURL(/\/sign-in\?error=link$/);
  expect((await other.cookies()).filter((c) => c.name.startsWith("sb-"))).toEqual([]);
  await other.close();
});

test("a member turns their own notices on and off, by keyboard, at 320 px", async ({
  page,
  browser,
}) => {
  await page.setViewportSize(NARROW);
  await page.goto("/sign-in?next=%2Fnotices");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Notices", exact: true })).toBeVisible();
  await expect(page.getByText("All are off.")).toContainText(OWNER);
  await expectAccessible(page);

  const digest = page.getByRole("region", { name: "Daily digest" });
  const status = page.getByRole("main").getByRole("status");
  await digest.getByRole("button", { name: "Turn on daily digest" }).focus();
  await page.keyboard.press("Enter");
  await expect(status).toContainText("Daily digest: now on.");
  await expect(status).toBeFocused();
  await expect(page.getByText("They go to")).toContainText(OWNER);
  await page.getByRole("button", { name: "Turn on invoice notices" }).click();
  await expect(status).toContainText("Invoice notices: now on.");
  await expectAccessible(page);

  // Another member of the same organization sees their own, and not whose others there are.
  const context = await browser.newContext();
  const other = await context.newPage();
  await other.goto("/sign-in?next=%2Fnotices");
  await signIn(other, REVIEWER);
  await expect(other.getByText("All are off.")).toContainText(REVIEWER);
  await expect(other.getByText(OWNER)).toHaveCount(0);
  await expect(other.getByText("Only an owner gets these.")).toBeVisible();
  await expect(other.getByRole("button", { name: "Turn on invoice notices" })).toHaveCount(0);
  await context.close();

  await page.reload();
  for (const name of ["Turn off daily digest", "Turn off invoice notices"]) {
    await page.getByRole("button", { name }).click();
    await expect(page.getByRole("button", { name })).toHaveCount(0);
  }
  await expect(page.getByText("All are off.")).toBeVisible();
});
