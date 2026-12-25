import { expect, test } from "@playwright/test";
import { signIn } from "./helpers";

const SUBJECT = "Order #48213 arrived damaged";

test("read the inbox and open a message", async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();

  const rows = page.getByRole("listitem");
  const times = await rows.locator("span.text-muted-foreground").allTextContents();
  const dates = times.filter((text) => text.endsWith("UTC"));
  expect(dates).toEqual([...dates].sort().reverse());

  await page.getByRole("link", { name: SUBJECT }).click();
  await expect(page.getByRole("heading", { name: SUBJECT })).toBeVisible();
  await expect(page.getByText("The table I ordered arrived with a broken leg.")).toBeVisible();

  await page.getByRole("link", { name: "Back to the inbox" }).click();
  await page.getByRole("link", { name: "Invoice INV-2026-1107" }).click();
  await expect(page.getByText("INV-2026-1107.pdf")).toBeVisible();
});

test("a message address leads through sign-in, and an unknown one is not found", async ({
  page,
}) => {
  const address = "/messages/00000000-0000-4000-8000-00000000dead";
  await page.goto(address);
  await expect(page).toHaveURL(`/sign-in?next=${encodeURIComponent(address)}`);
  await signIn(page);
  await expect(page).toHaveURL(address);
  await expect(page.getByText("Not found.")).toBeVisible();
});
