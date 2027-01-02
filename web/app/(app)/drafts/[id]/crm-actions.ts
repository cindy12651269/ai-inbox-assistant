"use server";

import { callApi, problemMessage } from "@/lib/api";
import { type ControlResult, settle } from "@/lib/control";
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
  return settle(result, path);
}
