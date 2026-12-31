"use server";

import { revalidatePath } from "next/cache";
import { type ApiResult, callApi, problemMessage } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { DraftDetail } from "@/lib/types";

/** Send, cancel, reconcile and resolve. Each call to the API is made once: nothing here retries. */

export type SendResult =
  | {
      kind: "outcome";
      outcome: string;
      reason: string | null;
      retryAt: string | null;
      draft: DraftDetail;
    }
  /** The API did nothing, and said why. */
  | { kind: "refused"; message: string; current: DraftDetail | null }
  | { kind: "signed-out" }
  /** It cannot be told whether anything happened. */
  | { kind: "uncertain"; current: DraftDetail | null };

type SendOut = { outcome: string; reason: string | null; retry_at: string | null; draft: DraftDetail };

export async function sendDraft(draftId: string, version: number): Promise<SendResult> {
  return post(draftId, "send", { expected_version: version });
}

/** Takes back the queued send that the reviewer saw, and no newer one. */
export async function cancelSend(draftId: string, requestId: string): Promise<SendResult> {
  return post(draftId, "cancel-send", { request_id: requestId });
}

/** Looks the message up in the mailbox. Never sends. */
export async function reconcileDraft(draftId: string): Promise<SendResult> {
  return post(draftId, "reconcile");
}

export async function resolveDraft(
  draftId: string,
  version: number,
  outcome: "sent" | "not_sent",
): Promise<SendResult> {
  return post(draftId, "resolve-send", { expected_version: version, outcome });
}

async function post(draftId: string, action: string, body?: object): Promise<SendResult> {
  // The arguments come from the browser: only a UUID may become part of an API path.
  if (!isUuid(draftId)) return { kind: "refused", message: problemMessage(404), current: null };
  const path = `/drafts/${draftId}`;
  const result: ApiResult<SendOut> = await callApi<SendOut>(`${path}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });

  // A blocked or failed send is answered with 409 or 502 and an outcome.
  const answer = (result.ok ? result.data : result.body) as Partial<SendOut> | undefined;
  if (typeof answer?.outcome === "string" && answer.draft) {
    // Only now: after a 401 or an outage a re-render would replace the page, and with it the
    // warning and the reviewer's text.
    revalidatePath("/", "layout");
    return {
      kind: "outcome",
      outcome: answer.outcome,
      reason: answer.reason ?? null,
      retryAt: answer.retry_at ?? null,
      draft: answer.draft,
    };
  }
  const status = result.ok ? 200 : result.status;
  if (status === 401) return { kind: "signed-out" };

  const read = await callApi<DraftDetail>(path);
  const current = read.ok ? read.data : null;
  if ([403, 404, 409, 422].includes(status)) {
    const detail = (answer as { detail?: unknown } | undefined)?.detail;
    const message = typeof detail === "string" ? `Refused: ${detail}.` : problemMessage(status);
    return { kind: "refused", message, current };
  }
  return { kind: "uncertain", current };
}
