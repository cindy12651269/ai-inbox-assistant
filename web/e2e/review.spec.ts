import { expect, type Page, test } from "@playwright/test";
import { signIn } from "./helpers";

// Each test decides a draft of its own: a decided draft cannot be decided again.

async function openDraft(page: Page, subject: string) {
  await page.goto("/");
  await page.getByRole("link", { name: subject }).click();
  await page.getByRole("link", { name: "Review the draft" }).click();
  await expect(page.getByText("Draft pending")).toBeVisible();
}

async function tickAll(page: Page) {
  for (const box of await page.getByRole("checkbox").all()) await box.check();
}

test.beforeEach(async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
});

test("approving needs every flag ticked, and sends nothing", async ({ page }) => {
  await openDraft(page, "Quote for office cleaning");
  const approve = page.getByRole("button", { name: "Approve as it is" });
  await expect(page.getByRole("checkbox").first()).toBeVisible();
  await approve.click();
  await expect(page.getByText("Tick every flag below")).toBeVisible();

  await tickAll(page);
  await approve.click();
  await expect(page.getByText("Approved. Nothing has been sent.")).toBeVisible();
  await expect(page.getByText("Draft approved")).toBeVisible();
  await expect(approve).toHaveCount(0);
});

test("an edit is saved, the original is kept, and a new flag must be ticked", async ({ page }) => {
  await openDraft(page, "Request for pricing - 50 chairs");
  const original = await page.locator("section p.bg-muted").innerText();
  await page.getByLabel("Reply", { exact: true }).fill("We will refund you $900 tomorrow.");
  await expect(page.getByRole("button", { name: "Approve as it is" })).toBeDisabled();
  const save = page.getByRole("button", { name: "Save edit and approve" });
  await save.click();
  await expect(page.getByText("Tick every flag below")).toBeVisible();
  await expect(page.getByLabel("Reply", { exact: true })).toHaveValue(/refund you \$900/);

  await tickAll(page);
  await save.click();
  await expect(page.getByText("Edit saved and approved.")).toBeVisible();
  await page.reload();
  await expect(page.getByText("We will refund you $900 tomorrow.")).toBeVisible();
  await expect(page.locator("section p.bg-muted")).toHaveText(original);
});

test("rejecting needs a reason", async ({ page }) => {
  await openDraft(page, "How much for a garden redesign?");
  const reject = page.getByRole("button", { name: "Reject" });
  await expect(reject).toBeDisabled();
  await page.getByLabel("Reason for rejecting").fill("Needs a site visit first");
  await reject.click();
  await expect(page.getByText("Draft rejected: Needs a site visit first")).toBeVisible();
});

test("a second reviewer's text is kept beside what the first one saved", async ({
  page,
  context,
}) => {
  await openDraft(page, "Technician never showed up");
  const other = await context.newPage();
  await openDraft(other, "Technician never showed up");

  await page.getByLabel("Reply", { exact: true }).fill("Sorry, we will call you to rebook.");
  await page.getByRole("button", { name: "Save edit and approve" }).click();
  await page.getByRole("checkbox", { name: "commitment" }).check(); // the edit raised it
  await page.getByRole("button", { name: "Save edit and approve" }).click();
  await expect(page.getByText("Edit saved and approved.")).toBeVisible();

  await other.getByLabel("Reply", { exact: true }).fill("My own longer answer.");
  await tickAll(other);
  await other.getByRole("button", { name: "Save edit and approve" }).click();
  await expect(other.getByText("Someone changed this draft meanwhile")).toBeVisible();
  await expect(other.getByText("Sorry, we will call you to rebook.")).toBeVisible();
  await expect(other.getByLabel("Your text (not saved)")).toHaveValue("My own longer answer.");
});

test("an ended sign-in does not lose the text", async ({ page, context }) => {
  await openDraft(page, "Charged twice");
  await page.getByLabel("Reply", { exact: true }).fill("We are checking the second charge.");
  await context.clearCookies();
  await tickAll(page);
  await page.getByRole("button", { name: "Save edit and approve" }).click();
  await expect(page.getByText("Your sign-in has ended. Your text is kept.")).toBeVisible();
  await expect(page.getByLabel("Reply", { exact: true })).toHaveValue(
    "We are checking the second charge.",
  );
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
});
