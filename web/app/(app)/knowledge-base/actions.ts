"use server";

import { revalidatePath } from "next/cache";
import { callApi, problemMessage } from "@/lib/api";
import { uploadProblem } from "@/lib/kb-upload";
import type { KbUpload } from "@/lib/types";

export type UploadResult =
  | { kind: "done"; document: KbUpload }
  | { kind: "signed-out" }
  | { kind: "problem"; message: string };

const problem = (message: string): UploadResult => ({ kind: "problem", message });

export async function uploadDocument(form: FormData): Promise<UploadResult> {
  const file = form.get("file");
  if (!(file instanceof File)) return problem("Choose a file first.");
  const refusal = uploadProblem(file);
  if (refusal) return problem(refusal);

  const result = await callApi<KbUpload>("/kb/documents", {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream", "X-File-Name": file.name },
    body: await file.arrayBuffer(),
  });
  if (result.ok) {
    revalidatePath("/knowledge-base");
    return { kind: "done", document: result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  // The API's messages are fixed sentences that quote nothing of the file.
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  if ([403, 409, 413, 422, 502].includes(result.status) && typeof detail === "string") {
    return problem(`Refused: ${detail}.`);
  }
  if (result.status === 403 || result.status === 404) return problem(problemMessage(result.status));
  return problem(
    "The upload could not be confirmed. Reload to check the list; sending the same file again is safe.",
  );
}
