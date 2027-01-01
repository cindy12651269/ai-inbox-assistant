"use client";

import { useRef, useState, useTransition } from "react";
import type { ControlResult } from "@/app/(app)/automation/actions";

/** The state a control shows, and one change to it at a time. What came of it is put in a status line
 * that takes the focus, because the button that was pressed may be gone. */
export function useControl<T>(initial: T) {
  const [state, setState] = useState(initial);
  const [seen, setSeen] = useState(initial);
  if (initial !== seen) {
    setSeen(initial);
    setState(initial);
  }
  const [notice, setNotice] = useState<{ text: string; signIn?: boolean }>();
  const [pending, start] = useTransition();
  const line = useRef<HTMLParagraphElement>(null);

  function change(call: () => Promise<ControlResult<T>>, done: (state: T) => string) {
    if (pending) return;
    start(async () => {
      let result: ControlResult<T>;
      try {
        result = await call();
      } catch {
        result = { kind: "problem", message: "The server could not be reached.", state: null };
      }
      start(() => {
        if (result.kind === "signed-out") {
          setNotice({ text: "Your sign-in has ended. Nothing was changed.", signIn: true });
        } else if (result.kind === "done") {
          setState(result.state);
          setNotice({ text: done(result.state) });
        } else {
          if (result.state) setState(result.state);
          const next = result.state
            ? "This is how it is now."
            : "Reload the page to see how it is now.";
          setNotice({ text: `${result.message} ${next}` });
        }
      });
      line.current?.focus();
    });
  }
  return { state, notice, pending, line, change };
}
