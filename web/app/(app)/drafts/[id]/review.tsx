"use client";

import { useState, useTransition } from "react";
import { decide, type Decision, type DecisionResult } from "@/app/(app)/drafts/[id]/actions";
import { CrmPanel } from "@/app/(app)/drafts/[id]/crm";
import { SendPanel } from "@/app/(app)/drafts/[id]/send";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { words } from "@/lib/format";
import { MAX_BODY, MAX_REASON } from "@/lib/limits";
import { signInPath } from "@/lib/next-path";
import type { DraftDetail } from "@/lib/types";

const box = "w-full rounded-md border p-3 text-sm break-words whitespace-pre-wrap";

type Notice = { text: string; signIn?: boolean };

/** The reviewer's text and ticks stay here whatever the API answers, and nowhere in storage. */
export function Review({
  initial,
  realMail,
  canSayNotSent,
}: {
  initial: DraftDetail;
  realMail: boolean;
  canSayNotSent: boolean;
}) {
  const [draft, setDraft] = useState(initial);
  const [text, setText] = useState(initial.body);
  // The page was rendered again, by an action here or in the contact panel: show what the server
  // holds now. A text that is not saved yet stays.
  const [seen, setSeen] = useState(initial);
  if (initial !== seen) {
    setSeen(initial);
    setDraft(initial);
    if (text === draft.body) setText(initial.body);
  }
  const [reason, setReason] = useState("");
  const [ticked, setTicked] = useState<string[]>([]);
  // Flags the API found on an edited text, on top of those of the draft.
  const [found, setFound] = useState<{ flags: string[]; reasons: string[] }>();
  const [notice, setNotice] = useState<Notice>();
  const [conflict, setConflict] = useState(false);
  const [pending, start] = useTransition();

  const open = draft.status === "pending";
  const edited = text !== draft.body;
  const flags = [...new Set([...draft.guardrail_flags, ...(found?.flags ?? [])])];
  const reasons = [...new Set([...draft.guardrail_reasons, ...(found?.reasons ?? [])])];

  function submit(decision: Decision) {
    start(async () => {
      setNotice(undefined);
      let result: DecisionResult;
      try {
        result = await decide(draft.id, decision);
      } catch {
        setNotice({ text: "The server could not be reached. Your text is still here." });
        return;
      }
      start(() => show(result, decision));
    });
  }

  function show(result: DecisionResult, decision: Decision) {
    if (result.kind === "done") {
      setDraft(result.draft);
      setText(result.draft.body);
      setFound(undefined);
      setConflict(false);
      const past = { approve: "Approved", edit: "Edit saved and approved", reject: "Rejected" };
      setNotice({
        text: result.changed
          ? `${past[decision.kind]}. Nothing has been sent.`
          : "This had already been done.",
      });
    } else if (result.kind === "flags") {
      setFound(result);
      setNotice({ text: "Tick every flag below, then try again." });
    } else if (result.kind === "conflict") {
      if (result.current) setDraft(result.current);
      setConflict(true);
      setNotice({
        text: result.current
          ? "Someone changed this draft meanwhile. Your text is kept; compare it with the current draft."
          : "This draft changed meanwhile and could not be read again. Copy your text and reload.",
      });
    } else if (result.kind === "signed-out") {
      if (!edited && !reason) {
        window.location.assign(signInPath(`/drafts/${draft.id}`));
        return;
      }
      setNotice({ text: "Your sign-in has ended. Your text is kept.", signIn: true });
    } else {
      setNotice({ text: result.message });
    }
  }

  const tick = (flag: string, on: boolean) =>
    setTicked((list) => (on ? [...list, flag] : list.filter((f) => f !== flag)));
  const acknowledged = ticked.filter((flag) => flags.includes(flag));

  return (
    <div className="mt-4 space-y-6">
      <p className="font-medium">
        Draft {words(draft.status)}
        {draft.rejection_reason && `: ${draft.rejection_reason}`}
      </p>
      <p role="alert" className="text-sm font-medium empty:hidden">
        {notice?.text}{" "}
        {notice?.signIn && (
          <a href="/sign-in" target="_blank" rel="noopener" className="underline">
            Sign in again in a new tab
          </a>
        )}
      </p>

      <SendPanel
        draft={draft}
        realMail={realMail}
        canSayNotSent={canSayNotSent}
        unsaved={edited}
        onDraft={(next) => {
          setDraft(next);
          if (!edited) setText(next.body);
          setNotice(undefined);
        }}
      />

      <CrmPanel draft={draft} onDraft={setDraft} />

      {flags.length > 0 && (
        <fieldset className="rounded-md border p-3" disabled={!open || pending}>
          <legend className="px-1 font-semibold">Guardrail flags</legend>
          {reasons.length > 0 && (
            <ul className="mb-2 list-disc pl-5 text-sm">
              {reasons.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}
          {flags.map((flag) => (
            <label key={flag} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={ticked.includes(flag)}
                onChange={(event) => tick(flag, event.target.checked)}
              />
              I have checked: {words(flag)}
            </label>
          ))}
        </fieldset>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <section>
          <h2 className="font-semibold">Original AI draft</h2>
          <p className={`mt-2 bg-muted ${box}`}>{draft.original_body}</p>
        </section>
        <section>
          {conflict && (
            <>
              <h2 className="font-semibold">Current draft</h2>
              <p className={`mt-2 mb-4 ${box}`}>{draft.body}</p>
            </>
          )}
          {open || edited ? (
            <>
              <Label htmlFor="reply">{open ? "Reply" : "Your text (not saved)"}</Label>
              <textarea
                id="reply"
                className={`mt-2 ${box}`}
                rows={12}
                maxLength={MAX_BODY}
                value={text}
                readOnly={!open || pending}
                onChange={(event) => setText(event.target.value)}
              />
            </>
          ) : (
            <>
              <h2 className="font-semibold">Reply</h2>
              <p className={`mt-2 ${box}`}>{draft.body}</p>
            </>
          )}
        </section>
      </div>

      {open && (
        <>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={pending || edited}
              onClick={() =>
                submit({ kind: "approve", version: draft.version, flags: acknowledged })
              }
            >
              Approve as it is
            </Button>
            <Button
              disabled={pending || !edited || !text.trim()}
              onClick={() =>
                submit({ kind: "edit", version: draft.version, flags: acknowledged, body: text })
              }
            >
              Save edit and approve
            </Button>
          </div>
          <div className="space-y-2">
            <Label htmlFor="reason">Reason for rejecting</Label>
            <textarea
              id="reason"
              className={box}
              rows={2}
              maxLength={MAX_REASON}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
            <Button
              variant="outline"
              disabled={pending || !reason.trim()}
              onClick={() => submit({ kind: "reject", version: draft.version, reason })}
            >
              Reject
            </Button>
          </div>
        </>
      )}

      <section>
        <h2 className="font-semibold">Cited passages</h2>
        {draft.cited_passages.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="mt-2 space-y-2">
            {draft.cited_passages.map((passage, index) => (
              <li key={index} className={box}>
                <span className="block font-medium">{passage.source}</span>
                {passage.text}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
