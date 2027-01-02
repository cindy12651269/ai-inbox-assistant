import { formatTime, words } from "@/lib/format";
import type { Invoice } from "@/lib/types";

/** What an error code means, and what a person can do. The codes are the API's (domain/accounting.py). */
const ERRORS: Record<string, string> = {
  timeout: "no answer within 10 seconds",
  connect_failed: "no connection",
  network_error: "the connection broke",
  server_error: "an error at QuickBooks",
  rate_limited: "QuickBooks asked for a pause",
  invalid_answer: "an answer that could not be read",
  worker_stopped: "the worker stopped during it",
  refused: "QuickBooks refused the values",
  customer_name_taken:
    "the name belongs to a vendor, an employee or an inactive customer, or differs only in capital letters",
  several_customers: "several customers have this name",
  customer_currency: "this customer has another currency",
  name_not_supported: "the customer name has characters that QuickBooks cannot store",
  number_taken: "another invoice has this number",
  number_not_supported: "the number is longer than 21 characters, or has characters that it cannot store",
  currency_not_enabled: "the company does not use this currency",
  company_not_supported: "only a company in the US is supported",
  item_missing: "the company has no service named Services",
  books_closed: "the books are closed for this date",
  lookup_unclear: "this customer has too many invoices to look for an earlier one",
  not_connected: "no connection to QuickBooks is set up",
  connection_ended: "the connection to QuickBooks has ended",
  client_refused: "QuickBooks refused the app's keys",
  not_allowed: "QuickBooks does not allow this",
};

/** Codes for which no attempt is used up: every invoice waits until a person has acted. */
const CONNECTION = ["not_connected", "connection_ended", "client_refused", "not_allowed"];

const why = (code: string) => ERRORS[code] ?? words(code);

/** Where the invoice stands. */
export function invoiceText(invoice: Invoice): string {
  const { state, error_code: error } = invoice;
  switch (state) {
    case "pending":
      if (error && CONNECTION.includes(error)) {
        return `Waiting: ${why(error)}. It goes on by itself once whoever runs the worker has renewed the connection. No attempt is used up.`;
      }
      if (invoice.attempts === 0) {
        return "Waiting to be created. It happens only while a worker that creates invoices is running.";
      }
      return `Not created yet. It is tried again${
        invoice.next_attempt_at ? ` after ${formatTime(invoice.next_attempt_at)}` : ""
      }.`;
    case "sending":
      return "Being created now.";
    case "synced":
      return `Created in QuickBooks${invoice.external_number ? ` as number ${invoice.external_number}` : ""}.`;
    case "failed":
      return `Not created${error ? `: ${why(error)}` : ""}. It is not tried again by itself.`;
    case "cancelled":
      return "Not created: the extraction was changed first.";
  }
}

/** "Attempts: 2 · last 2027-01-02 10:00 UTC (HTTP 500)" */
export function invoiceAttempts(invoice: Invoice): string {
  const { attempts, last_attempt_at: last, http_status: status, error_code: error } = invoice;
  const gave = [status !== null && `HTTP ${status}`, error && why(error)].filter(Boolean).join(", ");
  return `Attempts: ${attempts}${last ? ` · last ${formatTime(last)}` : ""}${gave ? ` (${gave})` : ""}`;
}

/** What a person should check in QuickBooks; null: nothing. */
export function invoiceWarning(invoice: Invoice, extractionVersion: number): string | null {
  if (invoice.state === "synced" && invoice.extraction_version !== extractionVersion) {
    return "The extraction was changed after that. The invoice in QuickBooks was not: correct it there if needed.";
  }
  if (invoice.state === "synced" && invoice.external_total !== null) {
    return `QuickBooks shows a total of ${invoice.external_total} ${invoice.values.currency}, not ${invoice.values.total}. Check the invoice there.`;
  }
  if (invoice.state === "failed" && invoice.may_exist) {
    return "The invoice may exist in QuickBooks although no clear answer came. Trying again looks for it first.";
  }
  return null;
}
