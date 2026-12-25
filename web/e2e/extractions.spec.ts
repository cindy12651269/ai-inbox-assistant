import { readFile } from "node:fs/promises";
import { expect, type Page, test } from "@playwright/test";
import { signIn } from "./helpers";

// The seed reads two invoices, both doubtful about the document number. Each test decides one.

async function openFromMessage(page: Page, subject: string, filename: string) {
  await page.goto("/");
  await page.getByRole("link", { name: subject }).click();
  await page.getByRole("link", { name: filename }).click();
  await expect(page.getByText("Status: needs review")).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
});

test("confidence and issues are shown, the file downloads, a correction is saved", async ({
  page,
}) => {
  await page.getByRole("link", { name: "Extractions" }).click();
  await expect(page.getByText("document number: low confidence")).toHaveCount(2);

  await openFromMessage(page, "Invoice INV-2026-1107", "INV-2026-1107.pdf");
  await expect(page.getByText("document number: low confidence")).toBeVisible();
  await expect(page.getByLabel("document number")).toHaveAccessibleDescription(/Confidence \d+%/);

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "Download the document" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/^document-[0-9a-f-]{36}\.pdf$/);
  expect((await readFile(await download.path())).subarray(0, 5).toString()).toBe("%PDF-");

  await page.getByLabel("document number").fill("INV-2026-1107");
  await expect(page.getByRole("button", { name: "Approve as it is" })).toBeDisabled();
  await page.getByRole("button", { name: "Save corrections and approve" }).click();
  await expect(page.getByText("Corrections saved and approved.")).toBeVisible();
  await expect(page.getByText("Status: corrected")).toBeVisible();
  await expect(page.getByLabel("document number")).toHaveValue("INV-2026-1107");
});

test("a blocking issue saves nothing, and a conflict keeps what was typed", async ({
  page,
  context,
}) => {
  await openFromMessage(page, "Overdue invoice reminder", "INV-2026-0981.pdf");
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
