"use server";

import { callApi, problemMessage } from "@/lib/api";
import { type ControlResult, settle } from "@/lib/control";
import type { Notices } from "@/lib/types";

export type NoticeKind = "invoice" | "digest";

/** Turns one of the caller's own notices on or off. The API takes the address from the sign-in. */
export async function setNotice(kind: NoticeKind, on: boolean): Promise<ControlResult<Notices>> {
  // The arguments come from the browser: only these may become part of an API path.
  if (!["invoice", "digest"].includes(kind)) {
    return { kind: "problem", message: problemMessage(404), state: null };
  }
  const result = await callApi<Notices>(`/notices/${kind}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ on: on === true }),
  });
  return settle(result, "/notices");
}
