import { readFile } from "node:fs/promises";
import { expect, type Page, test } from "@playwright/test";
import { expectAccessible, pushExtractions, REVIEWER, signIn } from "./helpers";

// The seed reads two invoices, and each test decides one. How sure Tesseract is differs between
// machines: INV-2026-0981 is always doubtful about the document number, INV-2026-1107 may be read
// without any issue and so skip the queue.

async function openFromMessage(page: Page, subject: string, filename: string) {
  await page.goto("/");
  await page.getByRole("link", { name: subject }).click();
  await page.getByRole("link", { name: filename }).click();
  await expect(page.getByText(/^Status: (needs review|validated)$/)).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
});

test("confidence is shown, the file downloads, a correction is saved", async ({ page }) => {
  await openFromMessage(page, "Invoice INV-2026-1107", "INV-2026-1107.pdf");
  const reopen = page.getByRole("button", { name: "Reopen for review" });
  if (await reopen.isVisible()) await reopen.click();
  await expect(page.getByText("Status: needs review")).toBeVisible();
  await expect(page.getByLabel("document number")).toHaveAccessibleDescription(/Confidence \d+%/);

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "Download the document" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/^document-[0-9a-f-]{36}\.pdf$/);
  expect((await readFile(await download.path())).subarray(0, 5).toString()).toBe("%PDF-");

  await page.getByLabel("document number").fill("INV-2026-1107-A");
  await expect(page.getByRole("button", { name: "Approve as it is" })).toBeDisabled();
  await page.getByRole("button", { name: "Save corrections and approve" }).click();
  await expect(page.getByText("Corrections saved and approved.")).toBeVisible();
  await expect(page.getByText("Status: corrected")).toBeVisible();
  await expect(page.getByLabel("document number")).toHaveValue("INV-2026-1107-A");

  // The decision queued it for the customer's webhook.
  const delivery = page.getByRole("region", { name: "Delivery" });
  await expect(delivery).toContainText("Waiting to be sent");
  await expect(delivery).toContainText("webhook at receiver.example");
});

test("a failed delivery is sent again by an owner, by keyboard", async ({ page, browser }) => {
  await page.getByRole("link", { name: "Extractions" }).click();
  await page.getByRole("link", { name: "corrected", exact: true }).click();
  await page.getByRole("link", { name: /invoice/ }).first().click();
  const delivery = page.getByRole("region", { name: "Delivery" });
  await expect(delivery).toContainText("Waiting to be sent");

  await pushExtractions(500);
  await page.reload();
  await expect(delivery).toContainText("Not delivered: every attempt failed");
  await expect(delivery).toContainText(/Attempts: 7 · last .* UTC \(HTTP 500\)/);
  await expectAccessible(page);

  const context = await browser.newContext({ viewport: { width: 375, height: 812 } });
  const other = await context.newPage();
  await other.goto("/sign-in");
  await signIn(other, REVIEWER);
  await expect(other.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await other.goto(page.url());
  await expect(other.getByText("Only an owner can send it again")).toBeVisible();
  await expect(other.getByRole("button", { name: "Send again…" })).toHaveCount(0);
  await expectAccessible(other);
  await context.close();

  const stale = await page.context().newPage();
  await stale.goto(page.url());
  const button = page.getByRole("button", { name: "Send again…" });
  await button.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Send this extraction again?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  // Announced: a status line that also takes the focus, because the button is gone.
  const line = delivery.getByRole("status");
  await expect(line).toHaveText("Queued again.");
  await expect(line).toBeFocused();
  await expect(delivery).toContainText("Waiting to be sent");
  await expect(button).toHaveCount(0);

  await stale.getByRole("button", { name: "Send again…" }).click();
  await stale.getByRole("dialog").getByRole("button", { name: "Send again" }).click();
  await expect(stale.getByRole("region", { name: "Delivery" }).getByRole("status")).toContainText(
    "Refused: the delivery changed meanwhile.",
  );
  await stale.close();

  await pushExtractions(200);
  await page.reload();
  await expect(delivery).toContainText("Delivered.");
  await expect(delivery).toContainText("Attempts: 1");

  await page.goto("/audit?action=push.requeued");
  await expect(page.getByRole("list", { name: "Audit entries" })).toContainText("push.requeued");
});

test("a blocking issue saves nothing, and a conflict keeps what was typed", async ({
  page,
  context,
}) => {
  await page.getByRole("link", { name: "Extractions" }).click();
  await expect(page.getByText("document number: low confidence")).toBeVisible();
  await openFromMessage(page, "Overdue invoice reminder", "INV-2026-0981.pdf");
  await expect(page.getByText("document number: low confidence")).toBeVisible();
  const other = await context.newPage();
  await openFromMessage(other, "Overdue invoice reminder", "INV-2026-0981.pdf");

  await page.getByLabel("total").fill("a lot");
  await page.getByRole("button", { name: "Save corrections and approve" }).click();
  await expect(page.getByText("Not saved.")).toBeVisible();
  await expect(page.getByText(/total: not a number \(must be corrected\)/)).toBeVisible();
  await expect(page.getByLabel("total")).toHaveValue("a lot");

  await other.getByRole("button", { name: "Approve as it is" }).click();
  await expect(other.getByText("Status: approved")).toBeVisible();

  await page.getByLabel("total").fill("570.00");
  await page.getByRole("button", { name: "Save corrections and approve" }).click();
  await expect(page.getByText("Someone changed this extraction meanwhile")).toBeVisible();
  await expect(page.getByText("Status: approved")).toBeVisible();
  await expect(page.getByLabel("total")).toHaveValue("560.00");
  await expect(page.getByText("total: 570.00")).toBeVisible();
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
});
