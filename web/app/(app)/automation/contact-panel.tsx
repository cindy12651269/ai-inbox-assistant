"use client";

import { changeContact, type ContactAction } from "@/app/(app)/automation/actions";
import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { Confirm } from "@/components/confirm";
import { channels, contactPauseText } from "@/lib/automation";
import type { ContactState } from "@/lib/types";

/** What is stored about the sender of a message, and how to stop replies to them. */
export function ContactPanel({
  messageId,
  initial,
}: {
  messageId: string;
  initial: ContactState;
}) {
  const { state, notice, pending, line, change } = useControl(initial);
  const act = (action: ContactAction, text: string) =>
    change(
      () => changeContact(messageId, action),
      () => text,
    );
  return (
    <section aria-label="Contact" className="mt-4 space-y-2 rounded-md border p-3">
      <h2 className="font-semibold">Contact</h2>
      <p className="text-sm break-all">{state.email}</p>
      <ul className="list-disc pl-5 text-sm">
        {!state.known && <li>Not a known contact, so nothing can be sent to them.</li>}
        {state.opted_out && <li>Opted out of every channel.</li>}
        {state.paused && <li>{contactPauseText(state)}</li>}
        {state.known && <li>Consent: {channels(state.consents)}</li>}
        {state.revoked.length > 0 && <li>Consent taken back: {channels(state.revoked)}</li>}
      </ul>
      <Notice ref={line} notice={notice} />
      <div className="flex flex-wrap gap-2 empty:hidden">
        {state.known && !state.opted_out && (
          <Confirm
            variant="outline"
            disabled={pending}
            {...(state.paused
              ? {
                  label: "Resume this contact…",
                  title: "Resume this contact?",
                  confirm: "Resume now",
                  onConfirm: () => act("resume", "Resumed. Replies to this contact can leave again."),
                }
              : {
                  label: "Pause this contact…",
                  title: "Pause this contact?",
                  confirm: "Pause now",
                  onConfirm: () => act("pause", "Paused. No reply leaves to this contact."),
                })}
          >
            <p className="break-all">{state.email}</p>
            <p>
              {state.paused
                ? "Replies can be sent again. Queued ones that are due and have not expired leave without asking again."
                : "No reply leaves to this contact until someone resumes it. Queued replies wait, and still expire at their time."}
            </p>
          </Confirm>
        )}
        {!state.opted_out && (
          <Confirm
            label="Opt out…"
            title="Opt this contact out?"
            confirm="Opt out for good"
            variant="outline"
            disabled={pending}
            onConfirm={() => act("opt-out", "Opted out of every channel. Nothing is sent to them.")}
          >
            <p className="break-all">{state.email}</p>
            <p>
              Nothing is sent to them any more, on any channel, and replies queued for them are
              cancelled.
            </p>
            <p className="font-medium">This cannot be undone in the app.</p>
          </Confirm>
        )}
      </div>
    </section>
  );
}
