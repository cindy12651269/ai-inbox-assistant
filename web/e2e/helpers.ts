import type { Page } from "@playwright/test";

export const OWNER = "owner@example.com";
/** Signs in with Supabase but belongs to no organization. */
export const STRANGER = "stranger@example.com";
export const PASSWORD = "e2e-only-password";

export async function signIn(page: Page, email = OWNER, password = PASSWORD) {
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}
