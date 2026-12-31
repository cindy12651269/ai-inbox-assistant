import { formatTime, words } from "@/lib/format";

const REASONS: Record<string, string> = {
  "no_consent:email": "this contact has not agreed to email",
  opted_out: "this contact has opted out",
  no_contact: "this sender is not a known contact",
  invalid_timezone: "this contact's time zone is not valid, so quiet hours cannot be checked",
  quiet_hours: "it is the contact's quiet hours",
  frequency_limit: "this contact has had as many messages as is allowed for now",
};

export type Action = "send" | "reconcile" | "resolve";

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
    case "deferred":
      return `Not sent: ${why}. You can try again after ${retryAt ? formatTime(retryAt) : "a while"}.`;
    case "blocked":
      return `Blocked, nothing was sent: ${why}.`;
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
