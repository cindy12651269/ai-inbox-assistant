"use client";

import { useState } from "react";
import { confirmInvoice, tryInvoiceAgain } from "@/app/(app)/extractions/[id]/actions";
import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { Confirm } from "@/components/confirm";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { ControlResult } from "@/lib/control";
import { invoiceAttempts, invoiceText, invoiceWarning } from "@/lib/invoicing";
import { MAX_CUSTOMER_NAME } from "@/lib/limits";
import type { ExtractionDetail, InvoiceValues } from "@/lib/types";

/** The extraction's invoice in QuickBooks. Nothing is created until a person has confirmed the values
 * here. Nothing is shown if QuickBooks is not set up, or the extraction cannot become an invoice. */
export function InvoicePanel({
  extraction,
  onExtraction,
}: {
  extraction: ExtractionDetail;
  onExtraction: (extraction: ExtractionDetail) => void;
}) {
  const { state, notice, pending, line, change } = useControl(extraction);
  const [typed, setTyped] = useState<string>();
  const panel = state.invoicing;
  if (!panel || (!panel.offer && !panel.invoice)) return null;
  const { offer, invoice } = panel;
  const warning = invoice && invoiceWarning(invoice, state.version);
  const vendor = state.fields.find((field) => field.name === "vendor")?.value ?? null;

  function press(call: () => Promise<ControlResult<ExtractionDetail>>, said: string) {
    change(
      async () => {
        const result = await call();
        if (result.kind === "done") setTyped(undefined);
        if ("state" in result && result.state) onExtraction(result.state);
        return result;
      },
      () => said,
    );
  }

  const dialog = (values: InvoiceValues) => (
    <Values
      values={values}
      vendor={vendor}
      name={panel.name_fixed ? values.customer_name : (typed ?? values.customer_name)}
      onName={panel.name_fixed ? undefined : setTyped}
    />
  );

  return (
    <section aria-label="Invoice" className="space-y-2 rounded-md border p-3 text-sm">
      <h2 className="text-base font-semibold">Invoice in QuickBooks</h2>
      {invoice ? (
        <>
          <p className="font-medium break-words">{invoiceText(invoice)}</p>
          {warning && <p className="font-medium break-words">{warning}</p>}
          <p className="break-words text-muted-foreground">{invoiceAttempts(invoice)}</p>
          <p className="break-words text-muted-foreground">
            {invoice.values.customer_name} · {invoice.values.total} {invoice.values.currency}
          </p>
        </>
      ) : (
        <p>None yet. You see the values and the customer before anything is created.</p>
      )}
      <Notice ref={line} notice={notice} />
      {offer && (
        <Confirm
          key="create"
          label="Create invoice in QuickBooks…"
          title="Create this invoice in QuickBooks?"
          confirm="Create invoice"
          disabled={pending}
          onConfirm={() =>
            press(
              () => confirmInvoice(state.id, state.version, typed ?? offer.customer_name),
              "Queued. The worker creates the invoice.",
            )
          }
        >
          {dialog(offer)}
        </Confirm>
      )}
      {invoice?.may_try_again && (
        <Confirm
          key="again"
          label="Try again…"
          title="Try to create this invoice again?"
          confirm="Try again"
          variant="outline"
          disabled={pending}
          onConfirm={() =>
            press(
              () =>
                tryInvoiceAgain(
                  state.id,
                  invoice.id,
                  invoice.version,
                  typed ?? invoice.values.customer_name,
                ),
              "Queued again.",
            )
          }
        >
          {dialog(invoice.values)}
        </Confirm>
      )}
      {invoice?.state === "failed" && !invoice.may_try_again && !offer && (
        <p>
          {panel.here
            ? "Only an owner can try it again, and only while the extraction is unchanged."
            : "QuickBooks is not set up now, so it cannot be tried again."}
        </p>
      )}
    </section>
  );
}

function Values({
  values,
  vendor,
  name,
  onName,
}: {
  values: InvoiceValues;
  vendor: string | null;
  name: string;
  /** Left out: the name can no longer be changed. */
  onName?: (name: string) => void;
}) {
  const rows = [
    ["Number", values.number ?? "none"],
    ["Invoice date", values.issue_date ?? "none"],
    ["Due date", values.due_date ?? "none"],
    ["Total", `${values.total} ${values.currency}`],
  ];
  return (
    <>
      <p id="customer-about" className="font-medium break-words">
        {onName
          ? `Check who the customer is. ${
              vendor ? `The document was issued by ${vendor}` : "The document names who issued it"
            }, which may not be who has to pay.`
          : "The customer can no longer be changed, because an invoice for it may exist already."}
      </p>
      <div className="space-y-1">
        <Label htmlFor="customer-name">Customer name</Label>
        <Input
          id="customer-name"
          aria-describedby="customer-about"
          autoComplete="off"
          maxLength={MAX_CUSTOMER_NAME}
          value={name}
          readOnly={!onName}
          onChange={(event) => onName?.(event.target.value)}
        />
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt>{label}</dt>
            <dd className="font-medium break-words">{value}</dd>
          </div>
        ))}
      </dl>
      <p>
        A customer with exactly this name is used, or made if there is none. The invoice has one line
        with the total and no tax added. QuickBooks may give it a number of its own, and nothing is
        emailed.
      </p>
    </>
  );
}
