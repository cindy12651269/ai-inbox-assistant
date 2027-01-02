"use client";

import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { tryCrmAgain } from "@/app/(app)/drafts/[id]/crm-actions";
import { Confirm } from "@/components/confirm";
import { crmAttempts, crmText } from "@/lib/crm";
import type { DraftDetail } from "@/lib/types";

/** Whether the customer's CRM heard of the approval. An owner may try a failed sync again. Nothing is
 * shown for a draft that was never queued. */
export function CrmPanel({
  draft,
  onDraft,
}: {
  draft: DraftDetail;
  onDraft: (draft: DraftDetail) => void;
}) {
  const { state, notice, pending, line, change } = useControl(draft);
  const crm = state.crm;
  if (!crm) return null;

  async function again(version: number) {
    const result = await tryCrmAgain(state.id, version);
    if ("state" in result && result.state) onDraft(result.state);
    return result;
  }

  return (
    <section aria-label="CRM" className="space-y-2 rounded-md border p-3 text-sm">
      <h2 className="text-base font-semibold">Your CRM</h2>
      <p className="font-medium">{crmText(crm)}</p>
      <p className="break-words text-muted-foreground">{crmAttempts(crm)}</p>
      <Notice ref={line} notice={notice} />
      {crm.may_try_again ? (
        <Confirm
          label="Try again…"
          title="Sync this approval again?"
          confirm="Try again"
          variant="outline"
          disabled={pending}
          onConfirm={() =>
            change(
              () => again(crm.version),
              () => "Queued again.",
            )
          }
        >
          <p>
            Your CRM gets the contact&apos;s address and name, a note that a reply was approved, and the
            open tasks of this message. Nothing is sent to the contact.
          </p>
          <p>What an earlier attempt finished is not done again.</p>
        </Confirm>
      ) : (
        crm.state === "failed" && (
          <p>
            {crm.set_up
              ? "Only an owner can try it again."
              : "No CRM is set up now, so it cannot be tried again."}
          </p>
        )
      )}
    </section>
  );
}
