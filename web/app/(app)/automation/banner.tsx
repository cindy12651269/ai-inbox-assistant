"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { orgPauseText } from "@/lib/automation";
import type { Automation } from "@/lib/types";

/** On every page while the org is paused. The layout is not rendered again when a person moves to
 * another page, so the state is read again there. `initial` is null if it could not be read. */
export function PauseBanner({ initial }: { initial: Automation | null }) {
  const path = usePathname();
  const [state, setState] = useState(initial);
  const [seen, setSeen] = useState(initial);
  if (initial !== seen) {
    setSeen(initial); // the server rendered the page again: that is the newest
    setState(initial);
  }
  const shownFor = useRef(path);
  useEffect(() => {
    if (shownFor.current === path) return;
    shownFor.current = path;
    const left = new AbortController();
    fetch("/automation/state", { signal: left.signal })
      .then(async (answer) => setState(answer.ok ? ((await answer.json()) as Automation) : null))
      .catch(() => {
        if (!left.signal.aborted) setState(null);
      });
    return () => left.abort();
  }, [path]);

  const text = state
    ? orgPauseText(state)
    : "It could not be checked whether sending is paused. Nothing is sent unless that is known.";
  // Always there, so that a screen reader announces the text when it appears.
  return (
    <div role="status" aria-label="Sending for the organization">
      {text && (
        <p className="border-b bg-muted px-4 py-2 text-sm">
          <strong>{text}</strong>{" "}
          {state && (
            <>
              No reply leaves. Drafts still wait for review.{" "}
              <Link href="/contacts" className="underline">
                See Contacts
              </Link>
            </>
          )}
        </p>
      )}
    </div>
  );
}
