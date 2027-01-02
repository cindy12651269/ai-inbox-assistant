"use client";

import { Notice } from "@/app/(app)/automation/notice";
import { useControl } from "@/app/(app)/automation/use-control";
import { type NoticeKind, setNotice } from "@/app/(app)/notices/actions";
import { Button } from "@/components/ui/button";
import type { Notices } from "@/lib/types";

const hour = (h: number) => `${String(h).padStart(2, "0")}:00 UTC`;

export function NoticesControl({ initial }: { initial: Notices }) {
  const { state, notice, pending, line, change } = useControl(initial);
  const offered: { kind: NoticeKind; title: string; what: string; may: boolean }[] = [
    {
      kind: "digest",
      title: "Daily digest",
      what: `How many drafts, extractions, tasks and failed sends are waiting, once a day${
        state.digest_hour === null ? "" : ` at ${hour(state.digest_hour)}`
      }. Nothing waiting, no email.`,
      may: true,
    },
    {
      kind: "invoice",
      title: "Invoice notices",
      what: "When Stripe reports that an invoice for your plan was paid, or that a payment failed.",
      may: state.may_have_invoice,
    },
  ];
  const any = state.digest || state.invoice;
  const moved = any && state.sign_in_address !== null && state.address !== state.sign_in_address;
  return (
    <>
      {!state.configured && (
        <p className="mt-4 rounded-md border p-3">
          Email is not set up on this server, so no notice can be sent or turned on.
        </p>
      )}
      <p className="mt-4 text-sm break-words">
        {any ? (
          <>
            They go to <strong className="break-all">{state.address}</strong>.
          </>
        ) : state.sign_in_address ? (
          <>
            All are off. They would go to{" "}
            <strong className="break-all">{state.sign_in_address}</strong>, the address you sign in
            with.
          </>
        ) : (
          "All are off. Your sign-in has no email address, so none can be turned on."
        )}
      </p>
      {moved && (
        <p className="mt-2 text-sm break-words">
          You now sign in with <strong className="break-all">{state.sign_in_address}</strong>. To use
          it, turn a notice off and on again.
        </p>
      )}
      <div className="mt-2">
        <Notice ref={line} notice={notice} />
      </div>
      {offered.map(({ kind, title, what, may }) => {
        const on = state[kind];
        const can = on || (may && state.configured && state.sign_in_address !== null);
        return (
          <section key={kind} aria-label={title} className="mt-4 space-y-2 rounded-md border p-3">
            <h2 className="font-semibold">
              {title}: {on ? "on" : "off"}
            </h2>
            <p className="text-sm">{what}</p>
            {!may && <p className="text-sm">Only an owner gets these.</p>}
            {can && (
              <Button
                key={String(on)} // a new button, so that its colors do not fade through each other
                variant={on ? "outline" : "default"}
                disabled={pending}
                onClick={() =>
                  change(
                    () => setNotice(kind, !on),
                    () => `${title}: now ${on ? "off" : "on"}.`,
                  )
                }
              >
                Turn {on ? "off" : "on"} {title.toLowerCase()}
              </Button>
            )}
          </section>
        );
      })}
    </>
  );
}
