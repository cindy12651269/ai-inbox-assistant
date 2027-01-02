import { expect, type Page, test } from "@playwright/test";
import { createInvoices, expectAccessible, REVIEWER, signIn } from "./helpers";

// Runs after extractions.spec.ts, which decides both documents, or alone. The accounting program is a
// stand-in in the test server's memory.

async function open(page: Page, subject: string, filename: string, email?: string) {
  await page.goto("/sign-in");
  await signIn(page, email);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await page.getByRole("link", { name: subject }).click();
  await page.getByRole("link", { name: filename }).click();
  await expect(page.getByText(/^Status: /)).toBeVisible();
  const approve = page.getByRole("button", { name: "Approve as it is" });
  if (await approve.isVisible()) await approve.click();
  await expect(page.getByText(/^Status: (validated|approved|corrected)$/)).toBeVisible();
}

const panel = (page: Page) => page.getByRole("region", { name: "Invoice" });

test("a reviewer checks the customer and creates an invoice, by keyboard, at 320 px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await open(page, "Invoice INV-2026-1107", "INV-2026-1107.pdf", REVIEWER);
  await expect(panel(page)).toContainText("None yet.");
  const button = page.getByRole("button", { name: "Create invoice in QuickBooks…" });
  await button.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Create this invoice in QuickBooks?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(dialog).toContainText("Check who the customer is.");
  await expect(dialog).toContainText(/Number\s*INV-2026-/); // OCR reads the rest differently
  await expect(dialog).toContainText(/Total\s*[\d.]+ [A-Z]{3}/);
  const name = dialog.getByLabel("Customer name");
  await expect(name).toHaveAccessibleDescription(/may not be who has to pay/);
  await expect(name).not.toHaveValue("");
  await expect(dialog.getByRole("textbox")).toHaveCount(1); // nothing else can be changed
  await expectAccessible(page);
  const inside = await dialog.evaluate((d) => d.scrollWidth <= d.clientWidth);
  expect(inside, "the dialog scrolls sideways").toBe(true);

  await page.keyboard.press("Escape");
  await expect(button).toBeFocused();
  await expect(panel(page)).toContainText("None yet.");

  await page.keyboard.press("Enter");
  await name.fill("Maple & Co");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(dialog.getByRole("button", { name: "Create invoice" })).toBeFocused();
  await page.keyboard.press("Enter");
  const line = panel(page).getByRole("status");
  await expect(line).toHaveText("Queued. The worker creates the invoice.");
  await expect(line).toBeFocused();
  await expect(panel(page)).toContainText("Waiting to be created.");
  await expect(panel(page)).toContainText("Maple & Co");
  await expect(button).toHaveCount(0);

  await createInvoices("connection_ended");
  await page.reload();
  await expect(panel(page)).toContainText("the connection to QuickBooks has ended");
  await expect(panel(page)).toContainText("Attempts: 0");

  await createInvoices(null);
  await page.reload();
  await expect(panel(page)).toContainText(/Created in QuickBooks as number \d+\./);
  await expect(panel(page)).toContainText(/Attempts: 1 · last .* UTC/);
  await expect(button).toHaveCount(0);
  await expectAccessible(page);

  await page.goto("/audit?action=invoice.confirmed");
  const entries = page.getByRole("list", { name: "Audit entries" });
  await expect(entries).toContainText("invoice.confirmed");
  await expect(entries).not.toContainText("Maple");
});

test("only an owner tries a failed invoice again, with another name", async ({ page, browser }) => {
  await open(page, "Overdue invoice reminder", "INV-2026-0981.pdf");
  const stale = await page.context().newPage();
  await stale.goto(page.url());
  await page.getByRole("button", { name: "Create invoice in QuickBooks…" }).click();
  await page.getByRole("button", { name: "Create invoice", exact: true }).click();
  await expect(panel(page)).toContainText("Waiting to be created.");

  // A second press, on a page that still offers it.
  await stale.getByRole("button", { name: "Create invoice in QuickBooks…" }).click();
  await stale.getByRole("button", { name: "Create invoice", exact: true }).click();
  await expect(panel(stale).getByRole("status")).toContainText(
    "Refused: this extraction has an invoice already.",
  );
  await expect(panel(stale)).toContainText("Waiting to be created.");
  await stale.close();

  await createInvoices("customer_name_taken");
  await page.reload();
  await expect(panel(page)).toContainText("Not created: the name belongs to a vendor");
  await expectAccessible(page);

  const context = await browser.newContext({ viewport: { width: 320, height: 640 } });
  const other = await context.newPage();
  await open(other, "Overdue invoice reminder", "INV-2026-0981.pdf", REVIEWER);
  await expect(panel(other)).toContainText("Only an owner can try it again");
  await expect(other.getByRole("button", { name: "Try again…" })).toHaveCount(0);
  await expectAccessible(other);
  await context.close();

  await page.getByRole("button", { name: "Try again…" }).click();
  const dialog = page.getByRole("dialog", { name: "Try to create this invoice again?" });
  await dialog.getByLabel("Customer name").fill("Another Customer");
  await dialog.getByRole("button", { name: "Try again" }).click();
  await expect(panel(page).getByRole("status")).toHaveText("Queued again.");

  // No clear answer until the attempts are used up: from then on the customer is fixed.
  await createInvoices("timeout");
  await page.reload();
  await expect(panel(page)).toContainText("The invoice may exist in QuickBooks");
  await expect(panel(page)).toContainText("Attempts: 7");
  await page.getByRole("button", { name: "Try again…" }).click();
  await expect(dialog.getByLabel("Customer name")).not.toBeEditable();
  await expect(dialog).toContainText("The customer can no longer be changed");
  await expectAccessible(page);
  await dialog.getByRole("button", { name: "Try again" }).click();
  await expect(panel(page).getByRole("status")).toHaveText("Queued again.");
  await createInvoices(null);
  await page.reload();
  await expect(panel(page)).toContainText("Created in QuickBooks");
  await expect(panel(page)).toContainText("Another Customer");
});
