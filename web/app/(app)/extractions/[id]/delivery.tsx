"use client";

import { sendAgain } from "@/app/(app)/extractions/[id]/actions";
import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { Confirm } from "@/components/confirm";
import { attemptsText, deliveryText, outdatedText } from "@/lib/delivery";
import type { ExtractionDetail } from "@/lib/types";

/** Whether the checked values reached the customer's own system. An owner may send a failed delivery
 * again. Nothing is shown for an extraction that was never queued. */
export function DeliveryPanel({
  extraction,
  onExtraction,
}: {
  extraction: ExtractionDetail;
  onExtraction: (extraction: ExtractionDetail) => void;
}) {
  const { state, notice, pending, line, change } = useControl(extraction);
  const delivery = state.delivery;
  if (!delivery) return null;
  const outdated = outdatedText(delivery, state);

  async function again(id: string, version: number) {
    const result = await sendAgain(state.id, id, version);
    if ("state" in result && result.state) onExtraction(result.state);
    return result;
  }

  return (
    <section aria-label="Delivery" className="space-y-2 rounded-md border p-3 text-sm">
      <h2 className="text-base font-semibold">Delivery to your system</h2>
      <p className="font-medium">{deliveryText(delivery)}</p>
      <p className="break-words text-muted-foreground">
        {attemptsText(delivery)}
        {delivery.host && ` · webhook at ${delivery.host}`}
      </p>
      {outdated && <p>{outdated}</p>}
      <Notice ref={line} notice={notice} />
      {delivery.may_send_again ? (
        <Confirm
          label="Send again…"
          title="Send this extraction again?"
          confirm="Send again"
          variant="outline"
          disabled={pending}
          onConfirm={() =>
            change(
              () => again(delivery.id, delivery.version),
              () => "Queued again.",
            )
          }
        >
          <p className="break-words">
            The document type and the fields go to {delivery.host}, as they are now.
          </p>
          <p>
            An earlier attempt may have arrived although it counted as failed. The event id stays the
            same, so a receiver that checks it does not count it twice.
          </p>
        </Confirm>
      ) : (
        delivery.state === "failed" && (
          <p>
            {delivery.host
              ? "Only an owner can send it again, and only while the extraction is unchanged."
              : "No webhook is set up now, so it cannot be sent again."}
          </p>
        )
      )}
    </section>
  );
}
