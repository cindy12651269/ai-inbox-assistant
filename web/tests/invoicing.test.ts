import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import { confirmInvoice, tryInvoiceAgain } from "@/app/(app)/extractions/[id]/actions";
import { InvoicePanel } from "@/app/(app)/extractions/[id]/invoice";
import { invoiceAttempts, invoiceText, invoiceWarning } from "@/lib/invoicing";
import type { ExtractionDetail, Invoice } from "@/lib/types";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const INVOICE = "1b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const values = {
  ...{ customer_name: "Maple & Co", number: "INV-1", issue_date: "2026-11-09", due_date: null },
  ...{ total: "1240.10", currency: "USD" },
};
const failed: Invoice = {
  ...{ id: INVOICE, version: 15, extraction_version: 2, state: "failed", values, attempts: 7 },
  ...{ last_attempt_at: "2027-01-02T10:00:00Z", next_attempt_at: null, http_status: 500 },
  ...{ error_code: "server_error", may_exist: false, external_number: null, external_total: null },
  may_try_again: true,
};
type Panel = NonNullable<ExtractionDetail["invoicing"]>;
const extraction = (invoicing: Partial<Panel> | null) =>
  ({
    ...{ id: ID, version: 2, status: "approved", fields: [] },
    invoicing: invoicing && { here: true, offer: null, name_fixed: false, invoice: null, ...invoicing },
  }) as unknown as ExtractionDetail;
const html = (invoicing: Partial<Panel> | null) =>
  renderToStaticMarkup(
    createElement(InvoicePanel, { extraction: extraction(invoicing), onExtraction: () => {} }),
  );

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("the calls", () => {
  it("confirm names the version that was seen and the customer, once", async () => {
    callApi.mockResolvedValue({ ok: true, data: extraction({}) });
    expect(await confirmInvoice(ID, 2, "Maple & Co")).toMatchObject({ kind: "done" });
    expect(callApi).toHaveBeenCalledTimes(1);
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/extractions/${ID}/invoice`);
    expect(JSON.parse(init.body)).toEqual({ expected_version: 2, customer_name: "Maple & Co" });
  });

  it("trying again names the invoice and its version", async () => {
    callApi.mockResolvedValue({ ok: true, data: extraction({}) });
    await tryInvoiceAgain(ID, INVOICE, 15, "Other");
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/extractions/${ID}/invoice/retry`);
    expect(JSON.parse(init.body)).toEqual({
      ...{ invoice_id: INVOICE, expected_version: 15, customer_name: "Other" },
    });
  });

  it.each([
    [409, "this extraction has an invoice already", /^Refused: this extraction has an invoice/],
    [422, "the customer name is empty", /^Refused: the customer name is empty\.$/],
    [422, [{ type: "x" }], /^No clear answer/],
    [503, undefined, /^No clear answer/],
  ])("read the state again after a %i", async (status, detail, message) => {
    callApi.mockResolvedValueOnce({ ok: false, status, body: { detail } });
    callApi.mockResolvedValueOnce({ ok: true, data: extraction({}) });
    const result = await confirmInvoice(ID, 2, "x");
    expect(result).toMatchObject({ kind: "problem", state: extraction({}) });
    expect("message" in result && result.message).toMatch(message);
  });

  it("call nothing for an id that is not a UUID", async () => {
    expect(await confirmInvoice("../drafts", 2, "x")).toMatchObject({ kind: "problem" });
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("the words", () => {
  it.each([
    [{ state: "pending", attempts: 0, error_code: null }, /^Waiting to be created\. It happens only/],
    [
      { state: "pending", next_attempt_at: "2027-01-02T10:30:00Z" },
      /^Not created yet\. It is tried again after 2027-01-02 10:30 UTC\.$/,
    ],
    [
      { state: "pending", attempts: 0, error_code: "connection_ended" },
      /^Waiting: the connection to QuickBooks has ended\..* No attempt is used up\.$/,
    ],
    [{ state: "sending" }, /^Being created now\.$/],
    [{ state: "synced", external_number: "1001" }, /^Created in QuickBooks as number 1001\.$/],
    [{ state: "synced" }, /^Created in QuickBooks\.$/],
    [{ state: "failed", error_code: "customer_name_taken" }, /^Not created: the name belongs to a/],
    [{ state: "cancelled" }, /^Not created: the extraction was changed first\.$/],
  ] as [Partial<Invoice>, RegExp][])("for %o", (part, text) => {
    expect(invoiceText({ ...failed, ...part })).toMatch(text);
  });

  it("count the attempts", () => {
    expect(invoiceAttempts(failed)).toBe(
      "Attempts: 7 · last 2027-01-02 10:00 UTC (HTTP 500, an error at QuickBooks)",
    );
    const fresh = { ...failed, attempts: 0, last_attempt_at: null, http_status: null };
    expect(invoiceAttempts({ ...fresh, error_code: null })).toBe("Attempts: 0");
  });

  it("warn of another total, and of an invoice that may exist", () => {
    expect(invoiceWarning(failed, 2)).toBeNull();
    expect(invoiceWarning({ ...failed, may_exist: true }, 2)).toMatch(/may exist in QuickBooks/);
    expect(invoiceWarning({ ...failed, state: "synced", external_total: "1339.20" }, 2)).toBe(
      "QuickBooks shows a total of 1339.20 USD, not 1240.10. Check the invoice there.",
    );
    expect(invoiceWarning({ ...failed, state: "synced" }, 2)).toBeNull();
    expect(invoiceWarning({ ...failed, state: "synced" }, 3)).toMatch(/was changed after that/);
  });
});

describe("the panel", () => {
  it("is not there if QuickBooks is not set up, or there is nothing to confirm", () => {
    expect(html(null)).toBe("");
    expect(html({})).toBe("");
  });

  it("offers the button, and has a line that is announced", () => {
    expect(html({ offer: values })).toContain("Create invoice in QuickBooks…");
    expect(html({ offer: values })).toMatch(/role="status"/);
    expect(html({ offer: values })).not.toContain("Try again");
  });

  it("offers a failed one again, or says why not", () => {
    expect(html({ invoice: failed })).toContain("Try again…");
    const not = { ...failed, may_try_again: false };
    expect(html({ invoice: not })).toContain("Only an owner can try it again");
    expect(html({ invoice: not, here: false })).toContain("QuickBooks is not set up now");
    expect(html({ invoice: { ...not, state: "synced" } })).not.toContain("again");
  });
});
