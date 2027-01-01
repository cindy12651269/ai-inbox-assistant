import { callApi } from "@/lib/api";
import type { Automation } from "@/lib/types";

/** For the banner, which outlives a move from page to page. The browser never calls the API. */
export async function GET() {
  const state = await callApi<Automation>("/automation");
  return Response.json(state.ok ? state.data : null, {
    status: state.ok ? 200 : state.status,
    headers: { "Cache-Control": "no-store" },
  });
}
