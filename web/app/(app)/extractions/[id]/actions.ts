"use server";

import { revalidatePath } from "next/cache";
import type { ControlResult } from "@/lib/control";
import { callApi, problemMessage } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { ExtractionDetail, Issue } from "@/lib/types";

export type ExtractionDecision =
  | { kind: "approve"; version: number }
  | {
      kind: "correct";
      version: number;
      fields: Record<string, string | null>;
      docType: string | null;
    }
  | { kind: "reject"; version: number; reason: string }
  | { kind: "reopen"; version: number };

export type ExtractionResult =
  | { kind: "done"; changed: boolean; extraction: ExtractionDetail }
  | { kind: "blocked"; issues: Issue[] }
  | { kind: "conflict"; current: ExtractionDetail | null }
  | { kind: "signed-out" }
  | { kind: "problem"; message: string };

type Reviewed = { changed: boolean; extraction: ExtractionDetail };

export async function review(id: string, decision: ExtractionDecision): Promise<ExtractionResult> {
  // The arguments come from the browser: only a UUID may become part of an API path.
  const body = isUuid(id) ? bodyFor(decision) : null;
  if (!body) return { kind: "problem", message: problemMessage(404) };

  const path = `/extractions/${id}`;
  const result = await callApi<Reviewed>(`${path}/${decision.kind}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (result.ok) {
    revalidatePath("/", "layout"); // the queue shows the new status
    return { kind: "done", ...result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  if (result.status === 409) {
    const current = await callApi<ExtractionDetail>(path);
    return { kind: "conflict", current: current.ok ? current.data : null };
  }
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  if (result.status === 422) {
    if (typeof detail === "string") return { kind: "problem", message: `Refused: ${detail}.` };
    const blocking = detail as { error?: string; issues?: Issue[] } | undefined;
    if (blocking?.error === "blocking_issues") {
      return { kind: "blocked", issues: blocking.issues ?? [] };
    }
  }
  return { kind: "problem", message: problemMessage(result.status) };
}

/** Puts a failed delivery back in the queue. `version` is the delivery's, as the page showed it. Made
 * once: nothing here retries. */
export async function sendAgain(
  id: string,
  deliveryId: string,
  version: number,
): Promise<ControlResult<ExtractionDetail>> {
  return change(id, "delivery/retry", { delivery_id: deliveryId, expected_version: version });
}

/** Queues the invoice with the values of this version of the extraction, as the page showed them. */
export async function confirmInvoice(
  id: string,
  version: number,
  customerName: string,
): Promise<ControlResult<ExtractionDetail>> {
  return change(id, "invoice", { expected_version: version, customer_name: customerName });
}

/** Puts a failed invoice back in the queue. `version` is the invoice's, as the page showed it. */
export async function tryInvoiceAgain(
  id: string,
  invoiceId: string,
  version: number,
  customerName: string,
): Promise<ControlResult<ExtractionDetail>> {
  return change(id, "invoice/retry", {
    invoice_id: invoiceId,
    expected_version: version,
    customer_name: customerName,
  });
}

/** One change to what belongs to an extraction. On a problem, its state is read again. */
async function change(
  id: string,
  what: string,
  body: object,
): Promise<ControlResult<ExtractionDetail>> {
  if (!isUuid(id)) return { kind: "problem", message: problemMessage(404), state: null };
  const path = `/extractions/${id}`;
  const result = await callApi<ExtractionDetail>(`${path}/${what}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (result.ok) {
    revalidatePath("/", "layout");
    return { kind: "done", state: result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  const now = await callApi<ExtractionDetail>(path);
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  const message =
    [403, 409, 422].includes(result.status) && typeof detail === "string"
      ? `Refused: ${detail}.`
      : "No clear answer: it may or may not have worked.";
  return { kind: "problem", message, state: now.ok ? now.data : null };
}

function bodyFor(decision: ExtractionDecision) {
  const expected_version = decision.version;
  switch (decision.kind) {
    case "approve":
    case "reopen":
      return { expected_version };
    case "correct":
      return { expected_version, fields: decision.fields, doc_type: decision.docType };
    case "reject":
      return { expected_version, reason: decision.reason };
    default:
      return null;
  }
}
