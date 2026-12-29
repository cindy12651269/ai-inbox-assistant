import { expect, type Page, test } from "@playwright/test";
import {
  cancelSubscription,
  expectAccessible,
  PASSWORD,
  payCheckout,
  REVIEWER,
  signIn,
} from "./helpers";

const SIZES = { desktop: { width: 1280, height: 720 }, "375 px": { width: 375, height: 812 } };

/** Presses the button and returns the address of the Stripe page it led to. */
async function toStripe(page: Page, button: string): Promise<string> {
  await page.getByRole("button", { name: button }).click();
  await expect(page.getByRole("heading", { name: "Stripe stand-in" })).toBeVisible();
  return page.url();
}

for (const [size, viewport] of Object.entries(SIZES)) {
  test(`sign up, see 50, upgrade to 1,000, cancel back to 50, ${size}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.route(/^https:\/\/(checkout|billing)\.stripe\.com\//, (route) =>
      route.fulfill({ contentType: "text/html", body: "<h1>Stripe stand-in</h1>" }),
    );
    await page.goto("/sign-up");
    await page.getByLabel("Email").fill(`billing-${viewport.width}@example.com`);
    await page.getByLabel(/^Password/).fill(PASSWORD);
    await page.getByRole("button", { name: "Sign up" }).click();
    await page.getByLabel("Organization name").fill(`Billing ${size}`);
    await page.getByRole("button", { name: "Create organization" }).click();
    await page.getByRole("link", { name: "Billing", exact: true }).click();
    await expect(page.getByText("0 of 50 used")).toBeVisible();
    await expectAccessible(page);

    const checkout = await toStripe(page, "Upgrade to Pro");
    expect(checkout).toMatch(/^https:\/\/checkout\.stripe\.com\/c\/pay\/cs_\d+$/);

    // Back before the webhook: nothing is granted.
    await page.goto("/billing?checkout=success");
    await expect(page.getByText("being confirmed")).toBeVisible();
    await expect(page.getByText("0 of 50 used")).toBeVisible();
    await expectAccessible(page);

    await payCheckout(checkout.split("/").pop()!);
    await page.reload();
    await expect(page.getByText("0 of 1,000 used")).toBeVisible();
    await expect(page.getByText("being confirmed")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Upgrade to Pro" })).toHaveCount(0);
    await expectAccessible(page);

    const portal = await toStripe(page, "Manage subscription");
    await cancelSubscription(portal.split("/").pop()!);
    await page.goto("/billing");
    await expect(page.getByText("0 of 50 used")).toBeVisible();
    await expect(page.getByRole("button", { name: "Upgrade to Pro" })).toBeVisible();
  });
}

test("a reviewer sees the plan and no buttons", async ({ page }) => {
  await page.goto("/sign-in?next=%2Fbilling");
  await signIn(page, REVIEWER);
  await expect(page.getByText(/of 50 used/)).toBeVisible();
  await expect(page.getByText("Only an owner can change the plan.")).toBeVisible();
  await expect(page.getByRole("button", { name: /Upgrade|Manage/ })).toHaveCount(0);
  await expectAccessible(page);
});
