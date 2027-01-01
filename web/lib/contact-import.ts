import { MAX_IMPORT_FILE_BYTES } from "@/lib/limits";
import type { ImportCounts, ImportRowError } from "@/lib/types";

/** The API's fields (api/app/domain/contact_import.py), in the order of the page. */
export const FIELDS = [
  { name: "email", label: "Email (required)" },
  { name: "name", label: "Name" },
  { name: "phone", label: "Phone" },
  { name: "last_interaction", label: "Last interaction" },
  { name: "timezone", label: "Time zone" },
  { name: "consent_email", label: "Consent: email" },
  { name: "consent_sms", label: "Consent: SMS" },
  { name: "consent_whatsapp", label: "Consent: WhatsApp" },
  { name: "consent_voice", label: "Consent: voice calls" },
  { name: "opt_out", label: "Opt-out" },
] as const;

/** What the owner agrees to. Other words need a new version, here and in the API (ADR 0036). */
export const STATEMENT = {
  version: "import-v1",
  text: "The people in this file whose consent says yes agreed to be contacted on that channel.",
};

/** Why a file cannot be sent at all, or null. Checked in the browser too: a Server Action refuses a
 * body over 1 MB before any of our code runs. */
export function fileProblem(file: { size: number }): string | null {
  return file.size > MAX_IMPORT_FILE_BYTES
    ? `The file is larger than ${MAX_IMPORT_FILE_BYTES.toLocaleString("en-US")} bytes.`
    : null;
}

/** Why the choices cannot be used, or null. `mapping` holds the chosen columns only. */
export function choiceProblem(
  mapping: Record<string, number>,
  timezone: string,
  columns: string[],
): string | null {
  if (mapping.email === undefined) return "Choose the column that holds the email address.";
  const chosen = Object.values(mapping);
  const twice = chosen.find((column, i) => chosen.indexOf(column) !== i);
  if (twice !== undefined) {
    return `${columnName(columns, twice)} is chosen for two fields. A column can fill only one.`;
  }
  if (!timezone) return "Choose a time zone for new contacts.";
  return null;
}

/** "Column 3 (Mobile)": two columns can have the same name, or none. */
export function columnName(columns: string[], column: number): string {
  const name = columns[column];
  return name ? `Column ${column + 1} (${name})` : `Column ${column + 1}`;
}

const REASONS: Record<string, string> = {
  bad_date: "Not a date with the year first, such as 2026-04-03",
  bad_email: "Not an email address",
  bad_phone: "Not a phone number with + and the country code, such as +886912345678",
  bad_timezone: "Not a known time zone, such as Asia/Taipei",
  bad_yes_no: "Not a clear yes or no (yes, y, true, 1, no, n, false, 0)",
  cell_count: "The row has more or fewer cells than the header",
  cell_too_long: "The cell is longer than 1,000 characters",
  consent_without_phone: "Says yes to a phone channel, but there is no phone number",
  control_character: "Holds a line break or a control character",
  future_date: "The date is in the future",
  name_too_long: "The name is longer than 200 characters",
  no_email: "No email address",
  repeated_email: "This email address is in the file more than once",
};

export function errorText({ reason, suggestion }: ImportRowError): string {
  const text = REASONS[reason] ?? "Cannot be read";
  return suggestion ? `${text}. Did you mean ${suggestion}?` : `${text}.`;
}

export const plural = (count: number, one: string, many: string) =>
  `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;

const contacts = (count: number) => plural(count, "contact", "contacts");

/** The two changes that the confirmation repeats. */
export function consentChanges(counts: ImportCounts): string[] {
  const gain =
    `${contacts(counts.gain_consent)} ${counts.gain_consent === 1 ? "gains" : "gain"} consent` +
    (counts.gain_consent_existing
      ? `, ${counts.gain_consent_existing.toLocaleString("en-US")} of them already in your contacts. Consent taken back before January 2027 was not recorded: if one of these did that, this gives it again.`
      : ".");
  const lose =
    `${contacts(counts.lose_consent)} ${counts.lose_consent === 1 ? "loses" : "lose"} consent` +
    (counts.lose_consent_new_phone
      ? ` (${counts.lose_consent_new_phone.toLocaleString("en-US")} because the phone number is a different one).`
      : ".");
  return [gain, lose];
}

/** What else the owner should know, only when there is something to say. */
export function warnings(counts: ImportCounts): string[] {
  return [
    counts.newly_opted_out > 0 &&
      `${contacts(counts.newly_opted_out)} will be opted out of every channel.`,
    counts.kept_opted_out > 0 &&
      `${contacts(counts.kept_opted_out)} opted out before and will stay opted out.`,
    counts.yes_ignored > 0 &&
      `Rows that say yes for a contact who is opted out, in the file or before: ${counts.yes_ignored.toLocaleString("en-US")}. The opt-out wins, and no consent from these rows is stored.`,
    counts.yes_revoked > 0 &&
      `Rows that say yes for a channel the contact took back before: ${counts.yes_revoked.toLocaleString("en-US")}. It stays taken back; a file cannot give it again.`,
    counts.invalid_asking_to_stop > 0 &&
      `Rows with errors that hold a “no” or an opt-out: ${counts.invalid_asking_to_stop.toLocaleString("en-US")}. That request is not imported either. They are marked below: correct them first.`,
  ].filter((text) => text !== false);
}
