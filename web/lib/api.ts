import "server-only";
import { headers } from "next/headers";
import { redirect } from "next/navigation";
import { apiUrl } from "@/lib/config";
import { signInPath } from "@/lib/next-path";
import { requestClient } from "@/lib/supabase";

/** `body` is what the API said with a refusal, when it sent JSON. */
export type ApiResult<T> =
  { ok: true; data: T } | { ok: false; status: number; body?: unknown };

/** One call to the review API as the signed-in reviewer. The API decides what they may do. */
export async function callApi<T>(path: string, init: RequestInit = {}): Promise<ApiResult<T>> {
  const base = apiUrl();
  const supabase = await requestClient();
  const { data, error } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  if (!token) {
    return { ok: false, status: error?.name === "AuthRetryableFetchError" ? 503 : 401 };
  }
  try {
    const sent = new Headers(init.headers);
    sent.set("Authorization", `Bearer ${token}`);
    const response = await fetch(base + path, { ...init, headers: sent, cache: "no-store" });
    if (!response.ok) {
      const body: unknown = await response.json().catch(() => undefined);
      return { ok: false, status: response.status, body };
    }
    return { ok: true, data: (await response.json()) as T };
  } catch {
    return { ok: false, status: 503 };
  }
}

export function problemMessage(status: number): string {
  if (status === 403) {
    return "Your account does not belong to an organization. Ask its owner to add you.";
  }
  if (status === 503) {
    return "The service or the sign-in check cannot be reached right now. Try again shortly.";
  }
  if (status === 404) return "Not found.";
  return "Something went wrong. Try again.";
}

/** A read for a page: 401 goes to sign-in and back, other failures become a message. */
export async function read<T>(
  path: string,
): Promise<{ ok: true; data: T } | { ok: false; message: string }> {
  const result = await callApi<T>(path);
  if (result.ok) return result;
  if (result.status === 401) redirect(signInPath((await headers()).get("x-path")));
  return { ok: false, message: problemMessage(result.status) };
}
