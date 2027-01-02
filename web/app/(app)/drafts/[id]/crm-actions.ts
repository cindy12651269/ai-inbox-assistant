"use server";

import { revalidatePath } from "next/cache";
import type { ControlResult } from "@/app/(app)/automation/actions";
import { callApi, problemMessage } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { DraftDetail } from "@/lib/types";

/** Puts a failed CRM sync back in the queue. `version` is the sync's, as the page showed it. Made once:
 * nothing here retries, and nothing is sent to the contact. */
export async function tryCrmAgain(
  draftId: string,
  version: number,
): Promise<ControlResult<DraftDetail>> {
  // The arguments come from the browser: only a UUID may become part of an API path.
  if (!isUuid(draftId)) return { kind: "problem", message: problemMessage(404), state: null };
  const path = `/drafts/${draftId}`;
  const result = await callApi<DraftDetail>(`${path}/crm/retry`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_version: version }),
  });
  if (result.ok) {
    revalidatePath("/", "layout");
    return { kind: "done", state: result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  const now = await callApi<DraftDetail>(path);
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  const message =
    [403, 409].includes(result.status) && typeof detail === "string"
      ? `Refused: ${detail}.`
      : "No clear answer: it may or may not have worked.";
  return { kind: "problem", message, state: now.ok ? now.data : null };
}
