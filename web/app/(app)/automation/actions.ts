"use server";

import { callApi, problemMessage } from "@/lib/api";
import { type ControlResult, settle } from "@/lib/control";
import { isUuid } from "@/lib/format";
import type { Automation, ContactState } from "@/lib/types";

/** Pause, resume and opt-out. Each call to the API is made once: nothing here retries. */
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
