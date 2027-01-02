import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

export const OWNER = "owner@example.com";
/** In the same organization, but not an owner. */
export const REVIEWER = "reviewer@example.com";
/** Signs in with Supabase but belongs to no organization. */
export const STRANGER = "stranger@example.com";
/** Made-up contacts, some of them with errors on purpose. */
export const CONTACTS_CSV = "../testdata/contacts.csv";
export const PASSWORD = "e2e-only-password";

export async function signIn(page: Page, email = OWNER, password = PASSWORD) {
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

/** No axe violation, and nothing wider than the window. */
export async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(", ")}`)).toEqual([]);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, `${page.url()} scrolls sideways`).toBeLessThanOrEqual(0);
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

/** What a person would do on Stripe's pages; the stand-in then sends the signed webhooks. */
export async function payCheckout(session: string) {
  await steer("/test/stripe/pay", { session });
}

export async function cancelSubscription(customer: string) {
  await steer("/test/stripe/cancel", { customer });
}

/** The worker that pushes extractions runs, and the receiver gives this answer to everything. */
export async function pushExtractions(httpStatus: number) {
  await steer("/test/push", { http_status: httpStatus });
}

/** The worker that syncs the CRM runs. 200: the CRM works; anything else is its answer to everything. */
export async function syncCrm(httpStatus: number) {
  await steer("/test/crm", { http_status: httpStatus });
}

/** The worker that creates invoices runs, and the accounting program has this problem. */
export async function createInvoices(
  problem: null | "customer_name_taken" | "timeout" | "connection_ended",
) {
  await steer("/test/invoices", { problem });
}

/** Who Microsoft says is signing in next; null: an account that Supabase refuses. */
export async function microsoftAccount(email: string | null) {
  await steer("/test/microsoft", { email });
}

/** The link in the newest sign-in email to this address; null: none was sent. */
export async function lastLink(email: string): Promise<string | null> {
  const response = await fetch(`${STAND_IN}/test/link?${new URLSearchParams({ email })}`);
  return ((await response.json()) as { link: string | null }).link;
}

async function steer(path: string, body: object) {
  const response = await fetch(STAND_IN + path, { method: "POST", body: JSON.stringify(body) });
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
}
