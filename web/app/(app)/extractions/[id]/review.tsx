"use client";

import Link from "next/link";
import { useState, useTransition } from "react";
import {
  review,
  type ExtractionDecision,
  type ExtractionResult,
} from "@/app/(app)/extractions/[id]/actions";
import { DeliveryPanel } from "@/app/(app)/extractions/[id]/delivery";
import { InvoicePanel } from "@/app/(app)/extractions/[id]/invoice";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatTime, words } from "@/lib/format";
import { MAX_REASON, MAX_VALUE } from "@/lib/limits";
import { signInPath } from "@/lib/next-path";
import type { ExtractionDetail, Issue } from "@/lib/types";

const box = "w-full rounded-md border p-3 text-sm break-words whitespace-pre-wrap";

type Notice = { text: string; signIn?: boolean };

const describe = (issue: Issue) =>
  `${words(issue.field)}: ${words(issue.problem)}${issue.blocking ? " (must be corrected)" : ""}`;

/** Only what the reviewer typed is kept in `edits`, so the other boxes follow the current values.
 * It stays whatever the API answers, and nowhere in storage. */
export function Review({ initial }: { initial: ExtractionDetail }) {
  const [extraction, setExtraction] = useState(initial);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [docType, setDocType] = useState("");
  const [reason, setReason] = useState("");
  const [refused, setRefused] = useState<Issue[]>([]);
  const [notice, setNotice] = useState<Notice>();
  const [pending, start] = useTransition();

  const open = extraction.status === "needs_review";
  const newType = docType && docType !== extraction.doc_type ? docType : null;
  const edited = Object.keys(edits).length > 0 || newType !== null;

  function submit(decision: ExtractionDecision) {
    start(async () => {
      setNotice(undefined);
      setRefused([]);
      let result: ExtractionResult;
      try {
        result = await review(extraction.id, decision);
      } catch {
        setNotice({ text: "The server could not be reached. Your values are still here." });
        return;
      }
      start(() => show(result, decision));
    });
  }

  function show(result: ExtractionResult, decision: ExtractionDecision) {
    if (result.kind === "done") {
      setExtraction(result.extraction);
      setEdits({});
      setDocType("");
      const past = {
        approve: "Approved.",
        correct: "Corrections saved and approved.",
        reject: "Rejected.",
        reopen: "Back in the review queue.",
      };
      setNotice({ text: result.changed ? past[decision.kind] : "This had already been done." });
    } else if (result.kind === "blocked") {
      setRefused(result.issues);
      setNotice({ text: "Not saved. These must be corrected first." });
    } else if (result.kind === "conflict") {
      if (result.current) setExtraction(result.current);
      setNotice({
        text: result.current
          ? "Someone changed this extraction meanwhile. What you typed is kept below."
          : "This extraction changed meanwhile and could not be read again. Copy your values and reload.",
      });
    } else if (result.kind === "signed-out") {
      if (!edited && !reason) {
        window.location.assign(signInPath(`/extractions/${extraction.id}`));
        return;
      }
      setNotice({ text: "Your sign-in has ended. Your values are kept.", signIn: true });
    } else {
      setNotice({ text: result.message });
    }
  }

  function type(name: string, value: string, current: string) {
    setEdits((all) => {
      const next = { ...all, [name]: value };
      if (value === current) delete next[name];
      return next;
    });
  }

  const version = extraction.version;
  const original = new Map(extraction.original_fields.map((f) => [f.name, f.value]));

  return (
    <div className="mt-4 space-y-6">
      <div>
        <h1 className="text-xl font-semibold">Extraction: {words(extraction.doc_type)}</h1>
        <p className="font-medium">
          Status: {words(extraction.status)}
          {extraction.rejection_reason && `: ${extraction.rejection_reason}`}
        </p>
        <p className="text-sm text-muted-foreground">
          Read by {extraction.ocr_engine}
          {extraction.reviewed_at && ` · reviewed ${formatTime(extraction.reviewed_at)}`}
        </p>
        <ul className="mt-2 text-sm">
          {extraction.sources.map((source, index) => (
            <li key={index} className="break-all">
              {source.filename} ·{" "}
              <Link href={`/messages/${source.message_id}`} className="underline">
                the message
              </Link>
            </li>
          ))}
        </ul>
        {/* Not a Link: nothing may fetch it ahead, since every download is recorded. */}
        <a href={`/extractions/${extraction.id}/document`} className="text-sm underline" download>
          Download the document
        </a>
      </div>

      <p role="alert" className="text-sm font-medium empty:hidden">
        {notice?.text}{" "}
        {notice?.signIn && (
          <a href="/sign-in" target="_blank" rel="noopener" className="underline">
            Sign in again in a new tab
          </a>
        )}
      </p>

      <DeliveryPanel extraction={extraction} onExtraction={setExtraction} />
      <InvoicePanel extraction={extraction} onExtraction={setExtraction} />

      <section>
        <h2 className="font-semibold">Validation issues</h2>
        {extraction.issues.length === 0 && refused.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="mt-1 list-disc pl-5 text-sm">
            {(refused.length > 0 ? refused : extraction.issues).map((issue, index) => (
              <li key={index}>{describe(issue)}</li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-3">
        <h2 className="font-semibold">Fields</h2>
        {extraction.fields.map((field) => {
          const current = field.value ?? "";
          const before = original.get(field.name) ?? null;
          return (
            <div key={field.name} className="space-y-1">
              <Label htmlFor={field.name}>{words(field.name)}</Label>
              <Input
                id={field.name}
                aria-describedby={`${field.name}-about`}
                maxLength={MAX_VALUE}
                value={open ? (edits[field.name] ?? current) : current}
                readOnly={!open || pending}
                onChange={(event) => type(field.name, event.target.value, current)}
              />
              <p id={`${field.name}-about`} className="text-sm break-words text-muted-foreground">
                {field.value === null
                  ? "Not found"
                  : `Confidence ${Math.round(field.confidence * 100)}%`}
                {field.page !== null && ` · page ${field.page}`}
                {before !== field.value && ` · was read as: ${before ?? "nothing"}`}
              </p>
            </div>
          );
        })}
      </section>

      {!open && edited && (
        <section>
          <h2 className="font-semibold">Your values (not saved)</h2>
          <ul className={`mt-2 ${box}`}>
            {Object.entries(edits).map(([name, value]) => (
              <li key={name}>
                {words(name)}: {value || "(cleared)"}
              </li>
            ))}
            {newType && <li>document type: {newType}</li>}
          </ul>
        </section>
      )}

      {open && (
        <>
          <div className="space-y-1">
            <Label htmlFor="doc-type">Document type</Label>
            <select
              id="doc-type"
              className="block rounded-md border bg-background p-2 text-sm"
              value={docType || extraction.doc_type}
              disabled={pending}
              onChange={(event) => setDocType(event.target.value)}
            >
              {extraction.doc_type === "unknown" && <option value="unknown">unknown</option>}
              <option value="invoice">invoice</option>
              <option value="quote">quote</option>
            </select>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={pending || edited}
              onClick={() => submit({ kind: "approve", version })}
            >
              Approve as it is
            </Button>
            <Button
              disabled={pending || !edited}
              onClick={() =>
                submit({ kind: "correct", version, fields: edits, docType: newType })
              }
            >
              Save corrections and approve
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
              onClick={() => submit({ kind: "reject", version, reason })}
            >
              Reject
            </Button>
          </div>
        </>
      )}

      {extraction.status === "validated" && (
        <Button
          variant="outline"
          disabled={pending}
          onClick={() => submit({ kind: "reopen", version })}
        >
          Reopen for review
        </Button>
      )}
    </div>
  );
}
