"use client";

import { useState, useTransition } from "react";
import {
  cancelSend,
  reconcileDraft,
  resolveDraft,
  sendDraft,
  type SendResult,
} from "@/app/(app)/drafts/[id]/send-actions";
import { Confirm } from "@/components/confirm";
import { Button } from "@/components/ui/button";
import { formatTime } from "@/lib/format";
import { signInPath } from "@/lib/next-path";
import { type Action, holdText, MAY_LEAVE_LATER, outcomeText, queuedText, workerText } from "@/lib/send-words";
import type { DraftDetail } from "@/lib/types";

const SENDABLE = ["approved", "edited", "send_failed"];

/** Sending is its own step, on an approved draft only, and always confirmed. A draft whose outcome
 * is unknown is never offered a send. */
export function SendPanel({
  draft,
  realMail,
  canSayNotSent,
  unsaved,
  onDraft,
}: {
  draft: DraftDetail;
  realMail: boolean;
  canSayNotSent: boolean;
  unsaved: boolean;
  onDraft: (draft: DraftDetail) => void;
}) {
  const [notice, setNotice] = useState<{ text: string; signIn?: boolean }>();
  // The server's state could not be read: offer nothing until the page is loaded again.
  const [stale, setStale] = useState(false);
  const [pending, start] = useTransition();

  if (draft.status === "rejected") return null;
  if (draft.message.source !== "email") {
    return (
      <section aria-label="Sending" className="rounded-md border p-3">
        <h2 className="font-semibold">Sending</h2>
        <p className="text-sm">
          This came from a web form, so the address is unverified and no reply is sent from here. To
          answer, write from your own mail client.
        </p>
      </section>
    );
  }
  if (draft.status === "pending") return null;

  function run(action: Action, call: () => Promise<SendResult>) {
    start(async () => {
      setNotice(undefined);
      let result: SendResult;
      try {
        result = await call();
      } catch {
        result = { kind: "uncertain", current: null };
      }
      start(() => show(action, result));
    });
  }

  function show(action: Action, result: SendResult) {
    if (result.kind === "outcome") {
      onDraft(result.draft);
      const { outcome, reason, retryAt } = result;
      setNotice({ text: outcomeText(action, outcome, reason, retryAt, realMail) });
      return;
    }
    if (result.kind === "signed-out") {
      if (!unsaved) {
        window.location.assign(signInPath(`/drafts/${draft.id}`));
        return;
      }
      setNotice({ text: "Your sign-in has ended. Your text is kept.", signIn: true });
      return;
    }
    if (result.current) onDraft(result.current);
    else setStale(true);
    const next = result.current
      ? "The status shown is what the server holds now."
      : "Reload the page before doing anything else.";
    const first =
      result.kind === "refused" ? result.message : "No clear answer: it may or may not have worked.";
    setNotice({ text: `${first} ${next}` });
  }

  const disabled = pending || stale;
  const queued = SENDABLE.includes(draft.status) ? draft.queued_send : null;
  return (
    <section aria-label="Sending" className="rounded-md border p-3">
      <h2 className="font-semibold">Sending</h2>
      {draft.status === "sent" && draft.sent_at && (
        <p className="text-sm">Sent {formatTime(draft.sent_at)}.</p>
      )}
      {SENDABLE.includes(draft.status) && draft.send_hold && (
        <p className="text-sm font-medium">{holdText(draft.send_hold)}</p>
      )}
      {queued && <p className="text-sm">{queuedText(queued, draft.send_hold)}</p>}
      {queued && queued.state !== "expired" && draft.send_worker && (
        <p className="text-sm">{workerText(draft.send_worker)}</p>
      )}
      {draft.send_error && (
        <p className="text-sm break-words text-muted-foreground">
          Last error: {draft.send_error}
        </p>
      )}
      <p role="status" className="text-sm font-medium empty:hidden">
        {notice?.text}{" "}
        {notice?.signIn && (
          <a href="/sign-in" target="_blank" rel="noopener" className="underline">
            Sign in again in a new tab
          </a>
        )}
      </p>

      {unsaved && SENDABLE.includes(draft.status) && (
        <p className="text-sm">
          Your text differs from the approved reply. Copy it if you need it, and reload the page to
          send the approved one.
        </p>
      )}

      <div className="mt-2 flex flex-wrap gap-2 empty:hidden">
        {SENDABLE.includes(draft.status) && (
          <Confirm
            label={pending ? "Sending…" : "Send…"}
            title="Send this reply?"
            confirm="Send now"
            disabled={disabled || unsaved}
            onConfirm={() => run("send", () => sendDraft(draft.id, draft.version))}
          >
            <p className="font-medium">
              {realMail
                ? "Real mail: this will reach the recipient."
                : "Fake mail: nothing leaves this computer."}
            </p>
            <p>{MAY_LEAVE_LATER}</p>
            {draft.send_worker && !draft.send_worker.running && (
              <p>{workerText(draft.send_worker)}</p>
            )}
            <p className="break-all">To: {draft.message.sender}</p>
            <p className="break-words">Subject: {draft.reply_subject}</p>
            <p className="max-h-64 overflow-auto rounded-md border p-2 break-words whitespace-pre-wrap">
              {draft.body}
            </p>
          </Confirm>
        )}
        {queued && queued.state !== "expired" && (
          <Button
            variant="outline"
            disabled={disabled}
            onClick={() => run("cancel", () => cancelSend(draft.id, queued.request_id))}
          >
            Cancel the queued send
          </Button>
        )}
        {(draft.status === "send_unknown" || draft.status === "sending") && (
          <Button
            disabled={disabled}
            onClick={() => run("reconcile", () => reconcileDraft(draft.id))}
          >
            Reconcile: look in the mailbox
          </Button>
        )}
        {draft.status === "send_unknown" && (
          <>
            {!canSayNotSent && (
              <p className="text-sm">
                This mailbox cannot show that a message was not sent. Check the mailbox (ask the
                recipient if needed), or reply by hand, and then mark it sent.
              </p>
            )}
            {(canSayNotSent ? (["sent", "not_sent"] as const) : (["sent"] as const)).map((outcome) => (
              <Confirm
                key={outcome}
                variant="outline"
                label={outcome === "sent" ? "It was sent" : "It was not sent"}
                title={outcome === "sent" ? "Record it as sent?" : "Record it as not sent?"}
                confirm="Record"
                disabled={disabled}
                onConfirm={() =>
                  run("resolve", () => resolveDraft(draft.id, draft.version, outcome))
                }
              >
                <p>
                  {outcome === "sent"
                    ? "Only if you have seen the message in the mailbox. This cannot be undone."
                    : "Only if the mailbox does not have it. It can then be sent again."}
                </p>
              </Confirm>
            ))}
          </>
        )}
      </div>
    </section>
  );
}
