import { expect, type Page, test } from "@playwright/test";
import { advanceClock, expectAccessible, failNextSend, signIn } from "./helpers";

// Each test sends a draft of its own, to a sender of its own.

async function openDraft(page: Page, subject: string) {
  await page.goto("/");
  await page.getByRole("link", { name: subject }).click();
  await page.getByRole("link", { name: "Review the draft" }).click();
  await expect(page.getByRole("heading", { name: `Reply to: ${subject}` })).toBeVisible();
}

async function approve(page: Page, subject: string) {
  await openDraft(page, subject);
  await expect(page.getByRole("button", { name: "Send…" })).toHaveCount(0);
  for (const box of await page.getByRole("checkbox").all()) await box.check();
  await page.getByRole("button", { name: "Approve as it is" }).click();
  await expect(page.getByText("Draft approved")).toBeVisible();
}

async function send(page: Page) {
  await page.getByRole("button", { name: "Send…" }).click();
  await page.getByRole("button", { name: "Send now" }).click();
}

const sending = (page: Page) => page.getByRole("region", { name: "Sending" });

test.beforeEach(async ({ page }) => {
  await page.goto("/sign-in");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
});

test("sign in, approve, confirm, send and audit", async ({ page }) => {
  await approve(page, "Overdue invoice reminder");
  await page.getByRole("button", { name: "Send…" }).click();
  const dialog = page.getByRole("dialog", { name: "Send this reply?" });
  await expect(dialog).toContainText("Fake mail: nothing leaves this computer.");
  await expect(dialog).toContainText("To: accounts@example.org");
  await expect(dialog).toContainText("Subject: Re: Overdue invoice reminder");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expectAccessible(page);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Draft approved")).toBeVisible();

  await send(page);
  await expect(sending(page).getByRole("status")).toContainText("Sent with fake mail");
  await expect(page.getByText("Draft sent")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Draft sent")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send…" })).toHaveCount(0);

  // The audit log has the two decisions of this draft, and no text of the mail.
  const draft = `draft:${new URL(page.url()).pathname.split("/").pop()}`;
  await page.getByRole("link", { name: "Audit", exact: true }).click();
  await page.getByLabel("Entity").fill(draft);
  await page.getByRole("button", { name: "Filter" }).click();
  const entries = page.getByRole("list", { name: "Audit entries" }).getByRole("listitem");
  await expect(entries.filter({ hasText: "draft.approve" })).toContainText("to status: approved");
  await expect(entries.filter({ hasText: "send.success" })).toContainText("to status: sent");
  await expect(page.getByRole("main")).not.toContainText("accounts@example.org");
  await expect(page.getByRole("main")).not.toContainText("Overdue invoice reminder");

  await page.getByLabel("Action").fill("send.success");
  await page.getByRole("button", { name: "Filter" }).click();
  await expect(entries).toHaveCount(1);
});

test("a contact without consent is blocked", async ({ page }) => {
  await approve(page, "Your monthly industry digest");
  await send(page);
  await expect(sending(page).getByRole("status")).toContainText(
    "Blocked, nothing was sent: this contact has not agreed to email.",
  );
  await expect(page.getByText("Draft approved")).toBeVisible();
});

test("quiet hours queue the send, which can be cancelled", async ({ page }) => {
  await approve(page, "Can I get an invoice for my order?");
  await advanceClock(10 * 3600); // 22:00 UTC
  try {
    await page.getByRole("button", { name: "Send…" }).click();
    await expect(page.getByRole("dialog")).toContainText("leaves later without asking you again");
    await page.getByRole("button", { name: "Send now" }).click();
    await expect(sending(page).getByRole("status")).toContainText(
      "Not sent now: it is the contact's quiet hours. The reply is queued until",
    );
    await page.reload();
    await expect(sending(page)).toContainText(/Queued, will be sent after .* 08:00 UTC/);
    await expect(sending(page)).toContainText("if the send worker is running");
    await expectAccessible(page);

    // No worker runs here: once it is late, the page says so.
    await advanceClock(11 * 3600);
    try {
      await page.reload();
      await expect(sending(page)).toContainText("The send worker may not be running.");
    } finally {
      await advanceClock(-11 * 3600);
    }
    await page.getByRole("button", { name: "Cancel the queued send" }).click();
    await expect(sending(page).getByRole("status")).toContainText("Cancelled. Nothing was sent");
    await expect(page.getByRole("button", { name: "Cancel the queued send" })).toHaveCount(0);
    await expect(page.getByText("Draft approved")).toBeVisible();
  } finally {
    await advanceClock(-10 * 3600);
  }
  await send(page);
  await expect(page.getByText("Draft sent")).toBeVisible();
});

test("a refused send can be sent again", async ({ page }) => {
  await approve(page, "Reschedule Thursday appointment");
  await failNextSend("rejected");
  await send(page);
  await expect(sending(page).getByRole("status")).toContainText("The send failed");
  await expect(page.getByText("Draft send failed")).toBeVisible();
  await send(page);
  await expect(page.getByText("Draft sent")).toBeVisible();
});

test("an unknown outcome is never offered a send, and reconcile finds it", async ({ page }) => {
  await approve(page, "Booking for December 12");
  await failNextSend("timeout_after_send");
  await send(page);
  await expect(page.getByText("Draft send unknown")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Send…" })).toHaveCount(0);
  await page.getByRole("button", { name: "Reconcile: look in the mailbox" }).click();
  await expect(page.getByText("Draft sent")).toBeVisible();
});

test("an unknown outcome is resolved as not sent only after the wait", async ({ page }) => {
  await approve(page, "Available slots next week?");
  await failNextSend("timeout_not_sent");
  await send(page);
  await expect(page.getByText("Draft send unknown")).toBeVisible();
  await page.getByRole("button", { name: "Reconcile: look in the mailbox" }).click();
  await expect(sending(page).getByRole("status")).toContainText("Not found in the mailbox");

  const notSent = async () => {
    await page.getByRole("button", { name: "It was not sent" }).click();
    await page.getByRole("button", { name: "Record", exact: true }).click();
  };
  await notSent();
  await expect(sending(page).getByRole("status")).toContainText("too early");
  await advanceClock(700);
  try {
    await notSent();
    await expect(page.getByText("Draft send failed")).toBeVisible();
    await send(page);
    await expect(page.getByText("Draft sent")).toBeVisible();
  } finally {
    await advanceClock(-700);
  }
});

test("a second tab cannot send what was sent", async ({ page, context }) => {
  await approve(page, "Job application - front desk");
  const other = await context.newPage();
  await openDraft(other, "Job application - front desk");
  await send(page);
  await expect(page.getByText("Draft sent")).toBeVisible();
  await send(other);
  await expect(sending(other).getByRole("status")).toContainText("Refused: draft was already sent.");
  await expect(other.getByRole("button", { name: "Send…" })).toHaveCount(0);
});
