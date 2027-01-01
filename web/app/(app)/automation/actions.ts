"use server";

import { revalidatePath } from "next/cache";
import { type ApiResult, callApi, problemMessage } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { Automation, ContactState } from "@/lib/types";

/** Pause, resume and opt-out. Each call to the API is made once: nothing here retries. */
export type ControlResult<T> =
  | { kind: "done"; state: T }
  | { kind: "signed-out" }
  /** `state` is what the server holds now, if it could be read. */
  | { kind: "problem"; message: string; state: T | null };

export type ContactAction = "pause" | "resume" | "opt-out";

/** `version` is the one the page showed: a page that is out of date changes nothing. */
export async function setOrgPause(
  paused: boolean,
  version: number,
): Promise<ControlResult<Automation>> {
  const result = await callApi<Automation>(`/automation/${paused ? "pause" : "resume"}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_version: version }),
  });
  return settle(result, "/automation");
}

export async function changeContact(
  messageId: string,
  action: ContactAction,
): Promise<ControlResult<ContactState>> {
  // The arguments come from the browser: only these may become part of an API path.
  if (!isUuid(messageId) || !["pause", "resume", "opt-out"].includes(action)) {
    return { kind: "problem", message: problemMessage(404), state: null };
  }
  const path = `/messages/${messageId}/contact`;
  return settle(await callApi<ContactState>(`${path}/${action}`, { method: "POST" }), path);
}

async function settle<T>(result: ApiResult<T>, path: string): Promise<ControlResult<T>> {
  if (result.ok) {
    revalidatePath("/", "layout"); // the banner, the draft and the inbox
    return { kind: "done", state: result.data };
  }
  if (result.status === 401) return { kind: "signed-out" };
  const now = await callApi<T>(path);
  const detail = (result.body as { detail?: unknown } | undefined)?.detail;
  const message =
    [403, 409].includes(result.status) && typeof detail === "string"
      ? `Refused: ${detail}.`
      : "No clear answer: it may or may not have worked.";
  return { kind: "problem", message, state: now.ok ? now.data : null };
}
