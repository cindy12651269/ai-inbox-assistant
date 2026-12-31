"use server";

import { callApi, problemMessage } from "@/lib/api";
import { fileProblem } from "@/lib/contact-import";
import type { ImportColumns, ImportCounts, ImportPreview } from "@/lib/types";

/** `changed`: the result is no longer the previewed one, and nothing was imported. */
export type ImportResult<T> =
  | { kind: "done"; data: T }
  | { kind: "signed-out" }
  | { kind: "changed" }
  | { kind: "problem"; message: string };

const problem = (message: string) => ({ kind: "problem", message }) as const;

export async function readColumns(form: FormData): Promise<ImportResult<ImportColumns>> {
  return post("/columns", form, UNREACHABLE);
}

/** `column` is "field:position", once per field. */
export async function previewImport(form: FormData): Promise<ImportResult<ImportPreview>> {
  return post(`/preview?${choices(form)}`, form, UNREACHABLE);
}

export async function runImport(
  form: FormData,
): Promise<ImportResult<{ import_id: string; counts: ImportCounts }>> {
  const query = choices(form);
  query.set("confirmed", text(form, "confirmed"));
  return post(`?${query}`, form, UNCONFIRMED, text(form, "digest"));
}

const UNREACHABLE = "The service cannot be reached right now. Your choices are kept; try again.";
const UNCONFIRMED =
  "The import could not be confirmed. Press Preview again: if it did go through, its contacts are shown as unchanged.";

function text(form: FormData, name: string): string {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
}

function choices(form: FormData): URLSearchParams {
  const query = new URLSearchParams({ timezone: text(form, "timezone") });
  for (const column of form.getAll("column")) query.append("column", String(column));
  return query;
}

async function post<T>(
  path: string,
  form: FormData,
  unknown: string,
  digest?: string,
): Promise<ImportResult<T>> {
  const file = form.get("file");
  if (!(file instanceof File)) return problem("Choose a file first.");
  const refusal = fileProblem(file);
  if (refusal) return problem(refusal);

  // The digest goes in a header: query strings are written to access logs.
  const headers = {
    "Content-Type": "application/octet-stream",
    ...(digest !== undefined && { "X-Import-Digest": digest }),
  };
  const body = await file.arrayBuffer();
  const result = await callApi<T>(`/contacts/import${path}`, { method: "POST", headers, body });
  if (result.ok) return { kind: "done", data: result.data };
  if (result.status === 401) return { kind: "signed-out" };
  const detail = (result.body as { detail?: { reason?: unknown; message?: unknown } } | undefined)
    ?.detail;
  if (detail?.reason === "changed") return { kind: "changed" };
  // The API's messages are fixed sentences that quote nothing of the file.
  if (typeof detail?.message === "string") return problem(`Refused: ${detail.message}.`);
  if (result.status === 403) return problem(problemMessage(403));
  return problem(unknown);
}
