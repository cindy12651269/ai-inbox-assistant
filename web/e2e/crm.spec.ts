import { expect, test } from "@playwright/test";
import { expectAccessible, REVIEWER, signIn, syncCrm } from "./helpers";

// A draft of its own: no other test decides on this one.
const SUBJECT = "Invoice INV-2026-1107";

test("an approval is synced to the CRM, and an owner tries a failed sync again", async ({
  page,
  browser,
}) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await page.getByRole("link", { name: SUBJECT }).click();
  await page.getByRole("link", { name: "Review the draft" }).click();
  await expect(page.getByRole("heading", { name: `Reply to: ${SUBJECT}` })).toBeVisible();
  const crm = page.getByRole("region", { name: "CRM" });
  await expect(crm).toHaveCount(0); // nothing before the approval

  await syncCrm(500); // the CRM is down, and the approval works all the same
  for (const box of await page.getByRole("checkbox").all()) await box.check();
  await page.getByRole("button", { name: "Approve as it is" }).click();
  await expect(page.getByText("Draft approved")).toBeVisible();
  await expect(crm).toContainText("Waiting to be synced");

  await syncCrm(500);
  await page.reload();
  await expect(crm).toContainText("Not synced: every attempt failed");
  await expect(crm).toContainText(/Attempts: 7 · last .* UTC \(HTTP 500\)/);
  await page.setViewportSize({ width: 320, height: 640 });
  await expectAccessible(page);

  const context = await browser.newContext({ viewport: { width: 320, height: 640 } });
  const other = await context.newPage();
  await other.goto("/sign-in");
  await signIn(other, REVIEWER);
  await expect(other.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await other.goto(page.url());
  await expect(other.getByText("Only an owner can try it again")).toBeVisible();
  await expect(other.getByRole("button", { name: "Try again…" })).toHaveCount(0);
  await expectAccessible(other);
  await context.close();

  const stale = await page.context().newPage();
  await stale.goto(page.url());
  const button = page.getByRole("button", { name: "Try again…" });
  await button.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Sync this approval again?" });
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(dialog).toContainText("Nothing is sent to the contact.");
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  // Announced: a status line that also takes the focus, because the button is gone.
  const line = crm.getByRole("status");
  await expect(line).toHaveText("Queued again.");
  await expect(line).toBeFocused();
  await expect(crm).toContainText("Waiting to be synced");
  await expect(button).toHaveCount(0);

  await stale.getByRole("button", { name: "Try again…" }).click();
  await stale.getByRole("dialog").getByRole("button", { name: "Try again" }).click();
  await expect(stale.getByRole("region", { name: "CRM" }).getByRole("status")).toContainText(
    "Refused:",
  );
  await stale.close();

  await syncCrm(200);
  await page.reload();
  await expect(crm).toContainText("Synced: the contact, the approval");
  await expect(crm).toContainText("Attempts: 1");
  await expectAccessible(page);

  await page.goto("/audit?action=crm.requeued");
  await expect(page.getByRole("list", { name: "Audit entries" })).toContainText("crm.requeued");
});
