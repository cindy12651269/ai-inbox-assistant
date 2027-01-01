import { formatTime, words } from "@/lib/format";
import type { DraftDetail } from "@/lib/types";

const REASONS: Record<string, string> = {
  "no_consent:email": "this contact has not agreed to email",
  opted_out: "this contact has opted out",
  no_contact: "this sender is not a known contact",
  invalid_timezone: "this contact's time zone is not valid, so quiet hours cannot be checked",
  org_paused: "sending is paused for the whole organization",
  contact_paused: "this contact is paused",
  quiet_hours: "it is the contact's quiet hours",
  frequency_limit: "this contact has had as many messages as is allowed for now",
};

export type Action = "send" | "cancel" | "reconcile" | "resolve";

const PAUSES = ["org_paused", "contact_paused"];

/** Why a reply cannot leave now, said before anyone presses Send. */
export const holdText = (hold: string) => `This reply cannot leave now: ${REASONS[hold] ?? words(hold)}.`;

/** What to tell the reviewer about an outcome of the send layer. */
export function outcomeText(
  action: Action,
  outcome: string,
  reason: string | null,
  retryAt: string | null,
  realMail: boolean,
): string {
  const why = reason ? (REASONS[reason] ?? words(reason)) : "no reason given";
  switch (outcome) {
    case "sent":
      if (action !== "send") return "Recorded as sent. Nothing was sent again.";
      return realMail ? "Sent." : "Sent with fake mail: nothing left this computer.";
    case "already_sent":
      return "It had already been sent. Nothing was sent again.";
    case "queued":
      return `Not sent now: ${why}. The reply is queued${retryAt ? ` until ${formatTime(retryAt)}` : ""}.`;
    case "cancelled":
      return "Cancelled. Nothing was sent, and the reply stays approved.";
    case "blocked":
      return `Blocked, nothing was sent: ${why}.`;
    case "paused":
      return `Nothing was sent or queued: ${why}.`;
    case "send_failed":
      return action === "resolve"
        ? "Recorded as not sent. You can send it again."
        : "The send failed: the mail provider did not accept the message. You can send it again.";
    case "send_unknown":
      return action === "reconcile"
        ? "Not found in the mailbox. It may still arrive there, so it stays unknown."
        : "It is not known whether the message left. Check the mailbox, then reconcile or resolve.";
    default:
      return `Outcome: ${words(outcome)}.`;
  }
}

/** Said before the reviewer confirms: pressing Send may also mean "later". */
export const MAY_LEAVE_LATER =
  "In this contact's quiet hours, or at their message limit, it is queued instead and leaves later " +
  "without asking you again. You can cancel it until then.";

/** What a queued send is waiting for. It never promises that the reply will leave. */
export function queuedText(
  queued: NonNullable<DraftDetail["queued_send"]>,
  hold: string | null = null,
): string {
  const due = formatTime(queued.due_at);
  if (queued.state !== "expired" && hold && PAUSES.includes(hold)) {
    return (
      `Queued, and held back while the pause lasts. If it cannot leave by ` +
      `${formatTime(queued.expires_at)}, it is not sent.`
    );
  }
  switch (queued.state) {
    case "queued":
      return (
        `Queued, will be sent after ${due}, if the send worker is running and the contact may ` +
        `still be written to. If it cannot leave by ${formatTime(queued.expires_at)}, it is not sent.`
      );
    case "overdue":
      return (
        `Not sent yet: it was due after ${due}. The send worker may not be running. ` +
        "You can send it now, or cancel it."
      );
    case "expired":
      return (
        `Not sent: it was due after ${due} and could not leave in time. ` +
        "Read it again, and send it if it is still right."
      );
  }
}
