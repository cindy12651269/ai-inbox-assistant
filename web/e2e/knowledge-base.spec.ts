import { expect, type Page, test } from "@playwright/test";
import { REVIEWER, signIn } from "./helpers";

const NAME = "e2e-returns.md";

async function open(page: Page, email?: string) {
  await page.goto("/sign-in");
  await signIn(page, email);
  await page.getByRole("link", { name: "Knowledge base" }).click();
  await expect(page.getByRole("heading", { name: "Knowledge base" })).toBeVisible();
}

async function upload(page: Page, name: string, content: Buffer | string) {
  await page
    .getByLabel("Upload a document")
    .setInputFiles({ name, mimeType: "text/markdown", buffer: Buffer.from(content) });
  await page.getByRole("button", { name: "Upload", exact: true }).click();
}

test("an owner adds a document, then replaces it", async ({ page }) => {
  await open(page);
  await expect(page.getByText("A file with the same name replaces the old one.")).toBeVisible();
  const row = page.getByRole("list", { name: "Documents" }).getByRole("listitem");

  await upload(page, NAME, "Returns are accepted for 30 days.");
  await expect(page.getByText(`${NAME} was added.`)).toBeVisible();
  await expect(row.filter({ hasText: NAME })).toContainText("First added");

  await upload(page, NAME, "Returns are accepted for 30 days.");
  await expect(page.getByText("nothing changed")).toBeVisible();

  await upload(page, NAME, "Returns are accepted for 60 days.");
  await expect(page.getByText("replaced the old file of that name")).toBeVisible();
  await expect(row.filter({ hasText: NAME })).toHaveCount(1);
});

test("a refused file stays chosen and nothing is added", async ({ page }) => {
  await open(page);
  const chosen = () =>
    page.getByLabel("Upload a document").evaluate((i: HTMLInputElement) => i.files?.[0]?.name);

  await upload(page, "e2e-latin1.txt", Buffer.from([0x63, 0x61, 0x66, 0xe9]));
  await expect(page.getByText(/^Refused: /)).toBeVisible();
  expect(await chosen()).toBe("e2e-latin1.txt");

  await upload(page, "café.md", "Opening hours.");
  await expect(page.getByText("This file name cannot be sent.")).toBeVisible();

  // Over Next's own 1 MB cap for Server Actions: it must be stopped before it is sent.
  await upload(page, "e2e-big.txt", "a".repeat(1_100_000));
  await expect(page.getByText("The file is larger than 200,000 bytes.")).toBeVisible();

  await page.reload();
  await expect(page.getByText(/e2e-latin1|café|e2e-big/)).toHaveCount(0);
});

test("a reviewer who is not an owner sees the list and no upload", async ({ page }) => {
  await open(page, REVIEWER);
  await expect(page.getByText("· reviewer")).toBeVisible();
  await expect(page.getByRole("list", { name: "Documents" })).toBeVisible();
  await expect(page.getByLabel("Upload a document")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Upload", exact: true })).toHaveCount(0);
});
