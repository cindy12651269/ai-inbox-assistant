import { expect, type Page, test } from "@playwright/test";
import { CONTACTS_CSV, expectAccessible, signIn } from "./helpers";

// Every page, at the desktop width and at 375 px. Nothing is decided here, so the other tests find
// the data as it was.

const SIZES = { desktop: { width: 1280, height: 720 }, "375 px": { width: 375, height: 812 } };

async function follow(page: Page, link: string) {
  await page.getByRole("link", { name: link, exact: true }).click();
}

for (const [size, viewport] of Object.entries(SIZES)) {
  test(`every page passes axe and fits, ${size}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto("/sign-in");
    await expectAccessible(page);
    await signIn(page);
    await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
    await expectAccessible(page);

    await page.getByRole("link", { name: "Invoice INV-2026-1107" }).click();
    await expect(page.getByRole("heading", { name: "Attachments" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "INV-2026-1107.pdf");
    await expect(page.getByRole("heading", { name: /^Extraction: / })).toBeVisible();
    await expectAccessible(page);

    await follow(page, "Inbox");
    await page.getByRole("link", { name: "Overdue invoice reminder" }).click();
    await follow(page, "Review the draft");
    await expect(page.getByRole("heading", { name: /^Reply to: / })).toBeVisible();
    await expectAccessible(page);

    await follow(page, "Tasks");
    await expect(page.getByRole("heading", { name: "Open tasks" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Extractions");
    await expect(page.getByRole("heading", { name: "Extractions" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Knowledge base");
    await expect(page.getByLabel("Upload a document")).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Contacts");
    await page.getByLabel("Import contacts from a CSV file").setInputFiles(CONTACTS_CSV);
    await expectAccessible(page);
    await page.getByRole("button", { name: "Read the file" }).click();
    await page.getByLabel("Time zone for new contacts").selectOption("Asia/Taipei");
    await page.getByRole("button", { name: "Preview" }).click(); // writes nothing
    await expect(page.getByRole("table", { name: "Rows with errors" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Usage");
    await expect(page.getByRole("table", { name: "Model calls by day" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Audit");
    await expect(page.getByRole("list", { name: "Audit entries" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Billing");
    await expect(page.getByRole("button", { name: "Upgrade to Pro" })).toBeVisible();
    await expectAccessible(page);
    await follow(page, "Notices");
    await expect(page.getByRole("region", { name: "Daily digest" })).toBeVisible();
    await expectAccessible(page);
  });
}
