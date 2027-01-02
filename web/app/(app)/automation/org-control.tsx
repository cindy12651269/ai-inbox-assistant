"use client";

import { setOrgPause } from "@/app/(app)/automation/actions";
import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { Confirm } from "@/components/confirm";
import { orgPauseText } from "@/lib/automation";
import type { Automation } from "@/lib/types";

/** Stops every reply of the organization. Any member may; only an owner may start it again. */
export function OrgPauseControl({ initial }: { initial: Automation }) {
  const { state, notice, pending, line, change } = useControl(initial);
  return (
    <section aria-label="Pause sending" className="mt-4 space-y-2 rounded-md border p-3">
      <h2 className="font-semibold">Pause sending</h2>
      <p className="text-sm">{orgPauseText(state) ?? "Sending is not paused."}</p>
      <Notice ref={line} notice={notice} />
      {!state.paused ? (
        <Confirm
          label="Pause all sending…"
          title="Pause all sending?"
          confirm="Pause now"
          variant="outline"
          disabled={pending}
          onConfirm={() =>
            change(
              () => setOrgPause(true, state.version),
              () => "Paused. No reply leaves until an owner resumes.",
            )
          }
        >
          <p>
            No reply leaves this organization, not even when someone presses Send. Queued replies wait,
            and still expire at their time. New messages are still triaged and drafted.
          </p>
          <p>
            Checked extractions still go to your own system, approvals to your CRM, and invoices that
            you confirmed to QuickBooks, if they are set up: that is no message to a contact. Nor are the
            emails that members turned on for themselves under Notices: they still go out.
          </p>
          <p>A reply that is being handed to the mail provider at this moment may still leave.</p>
          {!state.may_resume && <p className="font-medium">Only an owner can resume.</p>}
        </Confirm>
      ) : state.may_resume ? (
        <Confirm
          label="Resume sending…"
          title="Resume sending?"
          confirm="Resume now"
          disabled={pending}
          onConfirm={() =>
            change(
              () => setOrgPause(false, state.version),
              () => "Resumed. Replies can leave again.",
            )
          }
        >
          <p>
            Replies can be sent again. Queued replies that are due and have not expired leave without
            asking again, after every check.
          </p>
        </Confirm>
      ) : (
        <p className="text-sm">Only an owner of the organization can resume.</p>
      )}
    </section>
  );
}
