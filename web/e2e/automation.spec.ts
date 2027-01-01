import { expect, type Page, test } from "@playwright/test";
import { advanceClock, expectAccessible, REVIEWER, signIn } from "./helpers";

// The drafts used here belong to this file. Whatever fails, the org is resumed at the end.

const banner = (page: Page) =>
  page.getByRole("status", { name: "Sending for the organization" });
const sending = (page: Page) => page.getByRole("region", { name: "Sending", exact: true });
const contact = (page: Page) => page.getByRole("region", { name: "Contact", exact: true });
const pause = (page: Page) => page.getByRole("region", { name: "Pause sending" });
const SUBJECT = "Order #48213 arrived damaged";
const PAUSED = "Sending is paused for the whole organization";

async function enter(page: Page, email?: string) {
  await page.goto("/sign-in");
  await signIn(page, email);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
}

async function openMessage(page: Page, subject: string) {
  await page.goto("/");
  await page.getByRole("link", { name: subject }).click();
  await expect(contact(page)).toBeVisible();
}

async function approve(page: Page, subject: string) {
  await openMessage(page, subject);
  await page.getByRole("link", { name: "Review the draft" }).click();
  await expect(page.getByRole("heading", { name: `Reply to: ${subject}` })).toBeVisible();
  for (const box of await page.getByRole("checkbox").all()) await box.check();
  await page.getByRole("button", { name: "Approve as it is" }).click();
  await expect(page.getByText("Draft approved")).toBeVisible();
}

async function confirm(page: Page, open: string, press: string) {
  await page.getByRole("button", { name: open }).click();
  await page.getByRole("dialog").getByRole("button", { name: press }).click();
}

const send = (page: Page) => confirm(page, "Send…", "Send now");

async function resumeOrg(page: Page) {
  await page.goto("/contacts");
  const button = page.getByRole("button", { name: "Resume sending…" });
  await expect(pause(page)).toBeVisible();
  if (await button.isVisible()) await confirm(page, "Resume sending…", "Resume now");
  await expect(pause(page)).toContainText("Sending is not paused.");
}

test("a reviewer pauses the org, nothing leaves, and only an owner resumes", async ({
  page,
  browser,
}) => {
  await enter(page);
  await approve(page, "Thanks for the great collaboration");
  const draft = page.url();
  const context = await browser.newContext();
  const other = await context.newPage();
  try {
    await enter(other, REVIEWER);
    await other.getByRole("link", { name: "Contacts", exact: true }).click();
    await other.getByRole("button", { name: "Pause all sending…" }).click();
    const dialog = other.getByRole("dialog", { name: "Pause all sending?" });
    await expect(dialog).toContainText("Only an owner can resume.");
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
    await expectAccessible(other);
    await other.keyboard.press("Tab");
    await other.keyboard.press("Enter");
    await expect(pause(other).getByRole("status")).toContainText("Paused. No reply leaves");
    await expect(pause(other).getByRole("status")).toBeFocused();
    await expect(banner(other)).toContainText(`${PAUSED}, by you, since`);
    await expect(other.getByRole("button", { name: "Resume sending…" })).toHaveCount(0);
    await expectAccessible(other);

    // The owner's open page does not know yet: the server refuses all the same.
    await send(page);
    await expect(sending(page).getByRole("status")).toContainText(
      "Nothing was sent or queued: sending is paused for the whole organization.",
    );
    await expect(page.getByText("Draft approved")).toBeVisible();
    await page.reload();
    await expect(sending(page)).toContainText("This reply cannot leave now: sending is paused");
    for (const link of ["Inbox", "Audit", "Usage", "Billing"]) {
      await page.getByRole("link", { name: link, exact: true }).click();
      await expect(banner(page)).toContainText(`${PAUSED}, by member`);
    }
    await expectAccessible(page);
  } finally {
    await context.close();
    await resumeOrg(page);
  }
  await expect(banner(page)).toBeEmpty();
  await page.goto(draft);
  await send(page);
  await expect(page.getByText("Draft sent")).toBeVisible();
});

test("a stale page cannot resume over a newer pause, and the banner follows", async ({
  page,
  context,
}) => {
  await enter(page);
  try {
    await page.goto("/contacts");
    await confirm(page, "Pause all sending…", "Pause now");
    await expect(banner(page)).toContainText(PAUSED);
    const old = await context.newPage();
    await old.goto("/contacts");
    await resumeOrg(page);
    await confirm(page, "Pause all sending…", "Pause now");
    await expect(banner(page)).toContainText(PAUSED);

    await confirm(old, "Resume sending…", "Resume now");
    await expect(pause(old).getByRole("status")).toContainText("paused or resumed meanwhile");
    await expect(pause(old)).toContainText(PAUSED);

    await resumeOrg(page);
    await old.getByRole("link", { name: "Inbox", exact: true }).click(); // no reload
    await expect(banner(old)).toBeEmpty();
  } finally {
    await resumeOrg(page);
  }
});

test("a contact is paused, resumed and opted out on the draft page", async ({ page }) => {
  await enter(page);
  await approve(page, SUBJECT);
  await expect(contact(page)).toContainText("Consent: email");
  await confirm(page, "Pause this contact…", "Pause now");
  await expect(contact(page).getByRole("status")).toBeFocused();
  await expect(contact(page)).toContainText("Paused by you, since");
  await expect(sending(page)).toContainText("cannot leave now: this contact is paused"); // at once
  await send(page);
  await expect(sending(page).getByRole("status")).toContainText("this contact is paused");
  await expectAccessible(page);

  await confirm(page, "Resume this contact…", "Resume now");
  await expect(sending(page)).not.toContainText("cannot leave now");

  // Then an opt-out, which ends a queued reply and has no way back.
  await advanceClock(10 * 3600); // 22:00 UTC
  try {
    await send(page);
    await expect(sending(page)).toContainText("Queued, will be sent after");

    await page.getByRole("button", { name: "Opt out…" }).click();
    const dialog = page.getByRole("dialog", { name: "Opt this contact out?" });
    await expect(dialog).toContainText("This cannot be undone in the app.");
    await expectAccessible(page);
    await dialog.getByRole("button", { name: "Opt out for good" }).click();
    await expect(contact(page).getByRole("status")).toContainText("Opted out of every channel.");
    await expect(contact(page).getByRole("button")).toHaveCount(0);
    await expect(sending(page)).not.toContainText("Queued, will be sent");
    await expect(sending(page)).toContainText("cannot leave now: this contact has opted out");
  } finally {
    await advanceClock(-10 * 3600);
  }
  await send(page);
  await expect(sending(page).getByRole("status")).toContainText("this contact has opted out");
  await page.setViewportSize({ width: 375, height: 812 });
  await openMessage(page, SUBJECT);
  await expect(contact(page)).toContainText("Opted out of every channel.");
  await expectAccessible(page);

  await page.goto("/audit?action=contact.opt_out");
  const entry = page.getByRole("list", { name: "Audit entries" }).getByRole("listitem").first();
  await expect(entry).toContainText("queued ended: 1");
  await page.goto("/audit?action=send.request_void");
  await expect(
    page.getByRole("list", { name: "Audit entries" }).getByRole("listitem").first(),
  ).toContainText("reason code: opted out");
});
