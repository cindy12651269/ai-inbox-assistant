import { expect, test } from "@playwright/test";
import { microsoftAccount, OWNER, signIn, STRANGER } from "./helpers";

test("sign in, keep a session scripts cannot read, sign out", async ({ page, context }) => {
  await page.goto("/");
  await expect(page).toHaveURL("/sign-in");

  await signIn(page, OWNER, "not-the-password");
  await expect(page.getByRole("alert").filter({ hasText: "not right" })).toBeVisible();

  await signIn(page);
  await expect(page.getByText("Local test org · owner")).toBeVisible();
  await expect(page.getByText("Fake mail: nothing is sent")).toBeVisible();

  const session = (await context.cookies()).filter((c) => c.name.includes("-auth-token"));
  expect(session.length).toBeGreaterThan(0);
  for (const cookie of session) expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Lax" });
  expect(await page.evaluate(() => document.cookie)).not.toContain("auth-token");
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL("/sign-in");
  await page.goto("/");
  await expect(page).toHaveURL("/sign-in");
});

test("a user of no organization is asked to make one and sees nothing", async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page, STRANGER);
  await expect(page.getByRole("heading", { name: "Create your organization" })).toBeVisible();
  await expect(page.getByText("Local test org")).toHaveCount(0);
});

test("the page after sign-in is never on another site", async ({ page }) => {
  await page.goto("/sign-in?next=%2F%2Fevil.example.com");
  await signIn(page);
  await expect(page.getByText("Local test org · owner")).toBeVisible();
  expect(new URL(page.url()).host).toBe("127.0.0.1:3100");
});

test("sign in with Microsoft, through the stand-in", async ({ page, context }) => {
  await page.goto("/sign-in?next=%2Fusage");
  await page.getByRole("link", { name: "Sign in with Microsoft" }).click();
  await expect(page).toHaveURL("/usage");
  await expect(page.getByText("Local test org · owner")).toBeVisible();
  const names = (await context.cookies()).map((c) => c.name);
  expect(names.filter((n) => n.includes("code-verifier") || n === "ms-next")).toEqual([]);
});

test("a refused Microsoft account gets one message and no session", async ({ page, context }) => {
  await microsoftAccount(null);
  await page.goto("/sign-in");
  await page.getByRole("link", { name: "Sign in with Microsoft" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "did not work" })).toBeVisible();
  await expect(page).toHaveURL("/sign-in?error=microsoft");
  expect((await context.cookies()).filter((c) => c.name.startsWith("sb-"))).toEqual([]);
  await microsoftAccount("owner@example.com");
});
