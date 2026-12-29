import { expect, test } from "@playwright/test";
import { expectAccessible, signIn } from "./helpers";

test("this month's calls, an earlier month with none, at 375 px", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/sign-in");
  await signIn(page);
  await page.getByRole("link", { name: "Usage", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Usage" })).toBeVisible();
  // The seeded mail was triaged by the baseline model, which is free.
  await expect(page.getByRole("img", { name: /^Model calls per day/ })).toBeVisible();
  const models = page.getByRole("table", { name: "Model calls by model" });
  await expect(models.getByRole("row", { name: /keyword-baseline-v1/ })).toContainText("Free");
  await expect(page.getByText("not on your organization’s mail")).toBeVisible();
  await expectAccessible(page);

  const month = page.getByLabel("Month (UTC)");
  const earlier = await month.locator("option").nth(2).getAttribute("value");
  await month.selectOption(earlier!);
  await page.getByRole("button", { name: "Show" }).click();
  await expect(page).toHaveURL(`/usage?month=${earlier}`);
  await expect(page.getByText(/^No model calls in /)).toBeVisible();
  await expectAccessible(page);
});
