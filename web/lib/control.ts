import "server-only";
import { revalidatePath } from "next/cache";
import { type ApiResult, callApi } from "@/lib/api";

/** What came of one change that a person made with a control. */
export type ControlResult<T> =
  | { kind: "done"; state: T }
  | { kind: "signed-out" }
  /** `state` is what the server holds now, if it could be read. */
  | { kind: "problem"; message: string; state: T | null };

/** `path` is where the state can be read again. */
export async function settle<T>(result: ApiResult<T>, path: string): Promise<ControlResult<T>> {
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
