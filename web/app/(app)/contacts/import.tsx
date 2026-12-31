"use client";

import { type FormEvent, type ReactNode, useRef, useState, useTransition } from "react";
import {
  type ImportResult,
  previewImport,
  readColumns,
  runImport,
} from "@/app/(app)/contacts/actions";
import { PreviewResult } from "@/app/(app)/contacts/preview";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  choiceProblem,
  columnName,
  consentChanges,
  FIELDS,
  fileProblem,
  plural,
  STATEMENT,
} from "@/lib/contact-import";
import { MAX_IMPORT_FILE_BYTES, MAX_IMPORT_ROWS } from "@/lib/limits";
import type { ImportColumns, ImportCounts, ImportPreview } from "@/lib/types";

type Notice = { text: string; signIn?: boolean };

const SELECT =
  "block h-9 w-full rounded-md border border-input bg-background px-2 text-sm disabled:opacity-50";
const CHANGED =
  "The contacts or the file changed since the preview, so nothing was imported. This is the new preview. Check it, then confirm again.";
const NOT_SENT =
  "The file could not be sent. If you changed it since you chose it, choose it again. Otherwise the server could not be reached.";

/** Moves the focus to a step's heading when the step appears, so it is read out. */
const focusFirst = (heading: HTMLHeadingElement | null) => heading?.focus();

function Step({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="mt-6 space-y-3 rounded-md border p-3">
      <h2 ref={focusFirst} tabIndex={-1} className="font-semibold outline-none">
        {title}
      </h2>
      {children}
    </section>
  );
}

/** File, columns, preview, import. Changing a step takes away what followed from it. */
export function ContactImport() {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File>();
  const [found, setFound] = useState<ImportColumns>();
  const [mapping, setMapping] = useState<Record<string, number>>({});
  const [timezone, setTimezone] = useState("");
  const [preview, setPreview] = useState<ImportPreview>();
  const [agreed, setAgreed] = useState(false);
  const [done, setDone] = useState<ImportCounts>();
  const [notice, setNotice] = useState<Notice>();
  const [pending, start] = useTransition();

  function forgetPreview() {
    setPreview(undefined);
    setAgreed(false);
    setNotice(undefined);
  }

  function chooseFile(chosen: File | undefined) {
    forgetPreview();
    setFile(chosen);
    setFound(undefined);
    setDone(undefined);
  }

  /** Calls the server and shows a refusal. Returns the answer, or null after a refusal. */
  async function ask<T>(
    action: (form: FormData) => Promise<ImportResult<T>>,
    fields: [string, string][],
  ): Promise<T | "changed" | null> {
    const form = new FormData();
    form.set("file", file!);
    for (const [name, value] of fields) form.append(name, value);
    let result: ImportResult<T>;
    try {
      result = await action(form);
    } catch {
      start(() => setNotice({ text: NOT_SENT }));
      return null;
    }
    if (result.kind === "done") return result.data;
    if (result.kind === "changed") return "changed";
    const refusal: Notice =
      result.kind === "signed-out"
        ? { text: "Your sign-in has ended. Your choices are kept.", signIn: true }
        : { text: result.message };
    start(() => setNotice(refusal));
    return null;
  }

  const choices = (): [string, string][] => [
    ...Object.entries(mapping).map(([field, at]): [string, string] => ["column", `${field}:${at}`]),
    ["timezone", timezone],
  ];

  function read(event: FormEvent) {
    event.preventDefault();
    const refusal = file ? fileProblem(file) : "Choose a file first.";
    if (refusal) return setNotice({ text: refusal });
    start(async () => {
      setNotice(undefined);
      const answer = await ask(readColumns, []);
      if (!answer || answer === "changed") return;
      start(() => {
        setFound(answer);
        setMapping(answer.mapping);
      });
    });
  }

  async function showPreview(text?: string) {
    const answer = await ask(previewImport, choices());
    if (!answer || answer === "changed") return;
    start(() => {
      setPreview(answer);
      setAgreed(false);
      if (text) setNotice({ text });
    });
  }

  function check(event: FormEvent) {
    event.preventDefault();
    const refusal = choiceProblem(mapping, timezone, found!.columns);
    if (refusal) return setNotice({ text: refusal });
    start(async () => {
      forgetPreview();
      await showPreview();
    });
  }

  function run(event: FormEvent) {
    event.preventDefault();
    if (!agreed) return setNotice({ text: "Tick the box to confirm first." });
    start(async () => {
      setNotice(undefined);
      const answer = await ask(runImport, [
        ...choices(),
        ["digest", preview!.digest],
        ["confirmed", STATEMENT.version],
      ]);
      if (answer === "changed") return showPreview(CHANGED);
      if (!answer) return;
      start(() => {
        chooseFile(undefined);
        if (input.current) input.current.value = "";
        setDone(answer.counts);
      });
    });
  }

  function choose(field: string, value: string) {
    forgetPreview();
    const next = { ...mapping };
    if (value === "") delete next[field];
    else next[field] = Number(value);
    setMapping(next);
  }

  const toWrite = preview ? preview.counts.new + preview.counts.updated : 0;
  return (
    <>
      <form onSubmit={read} noValidate className="mt-4 space-y-2 rounded-md border p-3">
        <Label htmlFor="file">Import contacts from a CSV file</Label>
        <p id="file-about" className="text-sm text-muted-foreground">
          The first row holds the column names. At most {MAX_IMPORT_ROWS.toLocaleString("en-US")}{" "}
          rows and {MAX_IMPORT_FILE_BYTES.toLocaleString("en-US")} bytes, in UTF-8 (in Excel: “CSV
          UTF-8”). The file itself is not kept. Use made-up data only.
        </p>
        <Input
          ref={input}
          id="file"
          type="file"
          accept=".csv,text/csv"
          aria-describedby="file-about"
          disabled={pending}
          onChange={(event) => chooseFile(event.target.files?.[0])}
        />
        <Button type="submit" disabled={pending}>
          {pending && !found ? "Reading…" : "Read the file"}
        </Button>
      </form>

      {found && (
        <Step title="Check the columns">
          <form onSubmit={check} noValidate className="space-y-3">
            <p className="text-sm">
              {plural(found.rows, "row", "rows")} found. Choose which column fills each field. A
              consent that is not in the file, or an empty cell, changes nothing for a known contact
              and means no consent for a new one.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              {FIELDS.map(({ name, label }) => (
                <div key={name} className="min-w-0 space-y-1">
                  <Label htmlFor={`field-${name}`}>{label}</Label>
                  <select
                    id={`field-${name}`}
                    className={SELECT}
                    value={mapping[name] ?? ""}
                    disabled={pending}
                    onChange={(event) => choose(name, event.target.value)}
                  >
                    <option value="">Not in the file</option>
                    {found.columns.map((_, column) => (
                      <option key={column} value={column}>
                        {columnName(found.columns, column)}
                      </option>
                    ))}
                  </select>
                </div>
              ))}
            </div>
            <div className="space-y-1">
              <Label htmlFor="default-timezone">Time zone for new contacts without one</Label>
              <p id="zone-about" className="text-sm text-muted-foreground">
                Nothing is sent between 21:00 and 08:00 in a contact’s own time zone. Known contacts
                keep theirs.
              </p>
              <select
                id="default-timezone"
                className={SELECT}
                aria-describedby="zone-about"
                value={timezone}
                disabled={pending}
                onChange={(event) => {
                  forgetPreview();
                  setTimezone(event.target.value);
                }}
              >
                <option value="">Choose a time zone</option>
                {found.timezones.map((zone) => (
                  <option key={zone}>{zone}</option>
                ))}
              </select>
            </div>
            <Button type="submit" disabled={pending}>
              {pending && !preview ? "Checking…" : "Preview"}
            </Button>
          </form>
        </Step>
      )}

      {found && preview && (
        <Step key={preview.digest} title="Preview: nothing is imported yet">
          <PreviewResult preview={preview} columns={found.columns} />
          {toWrite === 0 ? (
            <p className="text-sm font-medium">There is nothing to import.</p>
          ) : (
            <form onSubmit={run} noValidate className="space-y-3 border-t pt-3">
              <div className="flex items-start gap-2 text-sm">
                <input
                  id="agreed"
                  type="checkbox"
                  className="mt-0.5 size-4 shrink-0"
                  aria-describedby="agreed-about"
                  checked={agreed}
                  disabled={pending}
                  onChange={(event) => {
                    setAgreed(event.target.checked);
                    setNotice(undefined);
                  }}
                />
                <div>
                  <label htmlFor="agreed" className="font-medium">
                    I confirm: {STATEMENT.text}
                  </label>
                  <p id="agreed-about">
                    {consentChanges(preview.counts).join(" ")} Your confirmation is recorded in the
                    audit log.
                  </p>
                </div>
              </div>
              <Button type="submit" disabled={pending}>
                {pending ? "Importing…" : `Import ${plural(toWrite, "contact", "contacts")}`}
              </Button>
            </form>
          )}
        </Step>
      )}

      {done && (
        <Step title="Import finished">
          <p className="text-sm">
            {done.new.toLocaleString("en-US")} added, {done.updated.toLocaleString("en-US")} updated,{" "}
            {done.unchanged.toLocaleString("en-US")} unchanged.{" "}
            {done.invalid > 0 &&
              `${plural(done.invalid, "row", "rows")} with errors ${done.invalid === 1 ? "was" : "were"} not imported.`}
          </p>
        </Step>
      )}

      <p role="alert" className="mt-4 text-sm font-medium break-words empty:hidden">
        {notice?.text}{" "}
        {notice?.signIn && (
          <a href="/sign-in" target="_blank" rel="noopener" className="underline">
            Sign in again in a new tab
          </a>
        )}
      </p>
    </>
  );
}
