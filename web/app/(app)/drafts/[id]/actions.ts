"use server";

import { revalidatePath } from "next/cache";
import { callApi, problemMessage } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { DraftDetail } from "@/lib/types";

/** Approve, edit or reject. None of them sends. */
export type Decision =
  | { kind: "approve"; version: number; flags: string[] }
  | { kind: "edit"; version: number; flags: string[]; body: string }
  | { kind: "reject"; version: number; reason: string };

export type DecisionResult =
  | { kind: "done"; changed: boolean; draft: DraftDetail }
  | { kind: "flags"; flags: string[]; reasons: string[] }
  | { kind: "conflict"; current: DraftDetail | null }
  | { kind: "signed-out" }
  | { kind: "problem"; message: string };

type Reviewed = { changed: boolean; draft: DraftDetail };

export async function decide(draftId: string, decision: Decision): Promise<DecisionResult> {
  // The arguments come from the browser: only a UUID may become part of an API path.
  const request = isUuid(draftId) ? requestFor(decision) : null;
  if (!request) return { kind: "problem", message: problemMessage(404) };

  const path = `/drafts/${draftId}`;
  const result = await callApi<Reviewed>(`${path}/${request.path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request.body),
  });
  if (result.ok) {
    revalidatePath("/", "layout"); // the inbox shows the new status
    return { kind: "done", ...result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  if (result.status === 409) {
    const current = await callApi<DraftDetail>(path);
    return { kind: "conflict", current: current.ok ? current.data : null };
  }
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  if (result.status === 422) {
    if (typeof detail === "string") return { kind: "problem", message: `Refused: ${detail}.` };
    const needed = detail as { error?: string; flags?: string[]; reasons?: string[] } | undefined;
    if (needed?.error === "acknowledgement_required") {
      return { kind: "flags", flags: needed.flags ?? [], reasons: needed.reasons ?? [] };
    }
  }
  return { kind: "problem", message: problemMessage(result.status) };
}

function requestFor(decision: Decision) {
  const expected_version = decision.version;
  switch (decision.kind) {
    case "approve":
      return { path: "approve", body: { expected_version, acknowledged_flags: decision.flags } };
    case "edit":
      return {
        path: "edit",
        body: { expected_version, acknowledged_flags: decision.flags, body: decision.body },
      };
    case "reject":
      return { path: "reject", body: { expected_version, reason: decision.reason } };
    default:
      return null;
  }
}
