import { expect, type Page, test } from "@playwright/test";
import { CONTACTS_CSV, REVIEWER, signIn } from "./helpers";

const FILE = "Import contacts from a CSV file";
const ZONE = "Time zone for new contacts without one";

async function open(page: Page, email?: string) {
  await page.goto("/sign-in");
  await signIn(page, email);
  await page.getByRole("link", { name: "Contacts", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Contacts", exact: true })).toBeVisible();
}

async function read(page: Page, content: string | Buffer) {
  await page
    .getByLabel(FILE)
    .setInputFiles({ name: "e2e.csv", mimeType: "text/csv", buffer: Buffer.from(content) });
  await page.getByRole("button", { name: "Read the file" }).click();
}

async function preview(page: Page, zone = "Asia/Taipei") {
  await page.getByLabel(ZONE).selectOption(zone);
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(heading(page, "Preview: nothing is imported yet")).toBeFocused();
}

const heading = (page: Page, name: string) => page.getByRole("heading", { name });
const count = (page: Page, label: string) =>
  page.getByRole("definition").and(page.locator(`dt:text-is("${label}") + dd`));
const changes = (page: Page) => page.getByRole("list", { name: "What changes" });
// Next keeps an alert of its own on every page.
const notice = (page: Page) => page.locator("main").getByRole("alert");

async function importNow(page: Page) {
  await page.getByRole("checkbox", { name: /^I confirm: / }).check();
  await page.getByRole("button", { name: /^Import \d/ }).click();
}

test("an owner maps, previews, confirms and imports; a second time nothing changes", async ({
  page,
}) => {
  await open(page);
  await page.getByLabel(FILE).setInputFiles(CONTACTS_CSV);
  await page.getByRole("button", { name: "Read the file" }).click();
  await expect(heading(page, "Check the columns")).toBeFocused();
  await expect(page.getByLabel("Phone", { exact: true })).toHaveValue("2"); // "Mobile"

  // No time zone is chosen for the person.
  await expect(page.getByLabel(ZONE)).toHaveValue("");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(notice(page)).toContainText("Choose a time zone");
  await preview(page);

  await expect(count(page, "New")).toHaveText("4");
  await expect(count(page, "Rows with errors")).toHaveText("6");
  await expect(changes(page)).toContainText("2 contacts gain consent.");
  await expect(changes(page)).toContainText("The opt-out wins");
  await expect(changes(page)).toContainText("Not imported: Column 11 (Internal notes).");
  const stored = page.getByRole("table", { name: "Contacts as they will be stored" });
  await expect(stored).toContainText("=Carla Rossi"); // plain text, not a formula
  await expect(stored.getByRole("row", { name: /dai\.nguyen/ })).toContainText("opted out");
  const errors = page.getByRole("table", { name: "Rows with errors" });
  await expect(errors).toContainText("Did you mean Asia/Tokyo?");
  const repeated = errors.getByRole("row", { name: /more than once/ });
  await expect(repeated).toHaveCount(2);
  await expect(repeated.last()).toContainText("Yes: holds a “no” or an opt-out");

  await page.getByRole("button", { name: "Import 4 contacts" }).click();
  await expect(notice(page)).toContainText("Tick the box to confirm first.");
  await importNow(page);
  await expect(heading(page, "Import finished")).toBeFocused();
  await expect(page.getByText("4 added, 0 updated, 0 unchanged.")).toBeVisible();

  await page.getByLabel(FILE).setInputFiles(CONTACTS_CSV);
  await page.getByRole("button", { name: "Read the file" }).click();
  await preview(page);
  await expect(count(page, "Unchanged")).toHaveText("4");
  await expect(page.getByText("There is nothing to import.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);

  await page.goto("/audit?action=contact.import");
  const entry = page.getByRole("list", { name: "Audit entries" }).getByRole("listitem");
  await expect(entry.first()).toContainText("created: 4");
  await expect(entry.first()).toContainText("invalid: 6");
});

test("an opt-out stays, and changing a choice takes the preview away", async ({ page }) => {
  await open(page);
  // Opted out in the seed.
  await read(page, "email,ok to mail\nprocurement@northwind.example.org,yes\n");
  await expect(page.getByLabel("Consent: email")).toHaveValue(""); // no name we know
  await page.getByLabel("Consent: email").selectOption("0");
  await page.getByLabel(ZONE).selectOption("UTC");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(notice(page)).toContainText("Column 1 (email) is chosen for two fields.");

  await page.getByLabel("Consent: email").selectOption("1");
  await preview(page, "UTC");
  await expect(changes(page)).toContainText("1 contact opted out before and will stay opted out.");
  await expect(page.getByText("There is nothing to import.")).toBeVisible();

  await page.getByLabel("Consent: email").selectOption("");
  await expect(heading(page, "Preview: nothing is imported yet")).toHaveCount(0);
});

test("contacts that changed since the preview are previewed again before anything is stored", async ({
  page,
  context,
}) => {
  await open(page);
  await read(page, "email,name,email consent\ne2e-race@example.com,Ada,yes\n");
  await preview(page);

  const other = await context.newPage();
  await other.goto("/contacts");
  await read(other, "email,opt out\ne2e-race@example.com,yes\n");
  await preview(other);
  await importNow(other);
  await expect(heading(other, "Import finished")).toBeVisible();

  await importNow(page);
  await expect(notice(page)).toContainText("so nothing was imported. This is the new preview.");
  await expect(changes(page)).toContainText("will stay opted out");
  await expect(page.getByRole("checkbox", { name: /^I confirm: / })).not.toBeChecked();
});

test("after the file is chosen, the keyboard is enough", async ({ page }) => {
  await open(page);
  await page.getByLabel(FILE).setInputFiles({
    name: "e2e.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("email,name\ne2e-keys@example.com,Kay\n"),
  });
  await page.getByLabel(FILE).focus();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(heading(page, "Check the columns")).toBeFocused();
  for (let i = 0; i < 11; i++) await page.keyboard.press("Tab"); // ten fields, then the zone
  await expect(page.getByLabel(ZONE)).toBeFocused();
  await page.keyboard.type("Asia/Taipei");
  await expect(page.getByLabel(ZONE)).toHaveValue("Asia/Taipei");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(heading(page, "Preview: nothing is imported yet")).toBeFocused();
  await page.keyboard.press("Tab"); // the table, which scrolls
  await expect(page.getByRole("region", { name: "Contacts as they will be stored" })).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Space");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(heading(page, "Import finished")).toBeFocused();
});

test("a file that cannot be read is refused with a reason", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "Read the file" }).click();
  await expect(notice(page)).toContainText("Choose a file first.");
  // Big5, as Excel saves a plain CSV on a Taiwanese system.
  await read(page, Buffer.from([0x65, 0x0a, 0xa4, 0xfd, 0xa4, 0x70, 0xa9, 0xfa]));
  await expect(notice(page)).toContainText("not UTF-8 text");
  await read(page, "ana@example.com,Ana\nben@example.com,Ben\n");
  await expect(notice(page)).toContainText("not the column names");
  // Over Next's own 1 MB cap for Server Actions: it must be stopped before it is sent.
  await read(page, "a".repeat(1_100_000));
  await expect(notice(page)).toContainText("The file is larger than 500,000 bytes.");
  await expect(heading(page, "Check the columns")).toHaveCount(0);
});

test("a reviewer who is not an owner is told who can import", async ({ page }) => {
  await open(page, REVIEWER);
  await expect(page.getByText("Only an owner of the organization can import")).toBeVisible();
  await expect(page.getByLabel(FILE)).toHaveCount(0);
});
