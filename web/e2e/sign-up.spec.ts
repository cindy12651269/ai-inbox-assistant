import { expect, test } from "@playwright/test";
import { expectAccessible, OWNER, PASSWORD, signIn } from "./helpers";

// A new user each time; the other tests' organization is left as it was.

const SIZES = { desktop: { width: 1280, height: 720 }, "375 px": { width: 375, height: 812 } };

for (const [size, viewport] of Object.entries(SIZES)) {
  test(`sign up, make an organization, see an empty inbox, ${size}`, async ({ page }) => {
    const email = `new-${viewport.width}@example.com`;
    await page.setViewportSize(viewport);
    await page.goto("/sign-in");
    await page.getByRole("link", { name: "Create an account" }).click();
    await expect(page.getByRole("heading", { name: "Sign up" })).toBeVisible();
    await expectAccessible(page);

    await page.getByLabel("Email").fill(email);
    await page.getByLabel(/^Password/).fill(PASSWORD);
    await page.getByRole("button", { name: "Sign up" }).click();
    await expect(page.getByRole("heading", { name: "Create your organization" })).toBeVisible();
    await expectAccessible(page);

    await page.getByLabel("Organization name").fill(`Riverside ${size}`);
    await page.getByRole("button", { name: "Create organization" }).click();
    await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
    await expect(page.getByText(`Riverside ${size} · owner`)).toBeVisible();
    await expect(page.getByText("No messages.")).toBeVisible();
    await expectAccessible(page);

    // It stays: the form is not shown again, at this or a later sign-in.
    await page.getByRole("button", { name: "Sign out" }).click();
    await signIn(page, email);
    await expect(page.getByText("No messages.")).toBeVisible();
    await expect(page.getByLabel("Organization name")).toHaveCount(0);
  });
}

test("an address that has an account is not told apart", async ({ page }) => {
  await page.goto("/sign-up");
  await page.getByLabel("Email").fill(OWNER);
  await page.getByLabel(/^Password/).fill("another-password");
  await page.getByRole("button", { name: "Sign up" }).click();
  const refusal = page.getByRole("alert").filter({ hasText: "could not be created" });
  await expect(refusal).toBeVisible();
  await expect(refusal).not.toContainText(/exists|registered/);
});
