"use client";

import { type FormEvent, useRef, useState, useTransition } from "react";
import { uploadDocument, type UploadResult } from "@/app/(app)/knowledge-base/actions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { uploadProblem } from "@/lib/kb-upload";
import { MAX_KB_DOCUMENTS, MAX_KB_FILE_BYTES } from "@/lib/limits";

type Notice = { text: string; signIn?: boolean };

const DONE = {
  created: "was added",
  replaced: "replaced the old file of that name",
  unchanged: "is already stored with the same content; nothing changed",
};

/** The chosen file stays chosen until it has been stored. */
export function Upload() {
  const input = useRef<HTMLInputElement>(null);
  const [notice, setNotice] = useState<Notice>();
  const [pending, start] = useTransition();

  function submit(event: FormEvent) {
    event.preventDefault();
    const file = input.current?.files?.[0];
    const refusal = file ? uploadProblem(file) : "Choose a file first.";
    if (!file || refusal) {
      setNotice({ text: refusal ?? "" });
      return;
    }
    const form = new FormData();
    form.set("file", file);
    start(async () => {
      setNotice(undefined);
      let result: UploadResult;
      try {
        result = await uploadDocument(form);
      } catch {
        setNotice({ text: "The server could not be reached. Your file is still chosen." });
        return;
      }
      start(() => show(result));
    });
  }

  function show(result: UploadResult) {
    if (result.kind === "done") {
      const { name, outcome } = result.document;
      setNotice({ text: `${name} ${DONE[outcome]}.` });
      if (input.current) input.current.value = "";
    } else if (result.kind === "signed-out") {
      setNotice({ text: "Your sign-in has ended. Your file is still chosen.", signIn: true });
    } else {
      setNotice({ text: result.message });
    }
  }

  return (
    <form onSubmit={submit} noValidate className="mt-4 space-y-2 rounded-md border p-3">
      <Label htmlFor="file">Upload a document</Label>
      <p id="file-about" className="text-sm text-muted-foreground">
        A .md or .txt file in UTF-8, at most {MAX_KB_FILE_BYTES.toLocaleString("en-US")} bytes, up
        to {MAX_KB_DOCUMENTS} documents.{" "}
        <strong>A file with the same name replaces the old one.</strong> Use made-up data only.
      </p>
      <Input
        ref={input}
        id="file"
        type="file"
        accept=".md,.txt"
        aria-describedby="file-about"
        disabled={pending}
        onChange={() => setNotice(undefined)}
      />
      <Button type="submit" disabled={pending}>
        {pending ? "Uploading…" : "Upload"}
      </Button>
      <p role="alert" className="text-sm font-medium break-words empty:hidden">
        {notice?.text}{" "}
        {notice?.signIn && (
          <a href="/sign-in" target="_blank" rel="noopener" className="underline">
            Sign in again in a new tab
          </a>
        )}
      </p>
    </form>
  );
}
