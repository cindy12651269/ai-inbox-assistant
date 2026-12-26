import type { Page } from "@playwright/test";

export const OWNER = "owner@example.com";
/** In the same organization, but not an owner. */
export const REVIEWER = "reviewer@example.com";
/** Signs in with Supabase but belongs to no organization. */
export const STRANGER = "stranger@example.com";
export const PASSWORD = "e2e-only-password";

export async function signIn(page: Page, email = OWNER, password = PASSWORD) {
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

const STAND_IN = "http://127.0.0.1:54321";

/** The next send fails this way (api/tests/e2e_server.py). */
export async function failNextSend(
  mode: "rejected" | "timeout_not_sent" | "timeout_after_send",
) {
  await steer("/test/fail-next", { mode });
}

/** Moves the API's clock, which starts at 12:00 UTC. */
export async function advanceClock(seconds: number) {
  await steer("/test/advance", { seconds });
}

async function steer(path: string, body: object) {
  const response = await fetch(STAND_IN + path, { method: "POST", body: JSON.stringify(body) });
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
}
