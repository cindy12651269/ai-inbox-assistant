import { problemMessage, requestApi } from "@/lib/api";
import { isUuid } from "@/lib/format";
import { signInPath } from "@/lib/next-path";

// What the API says about the file. Nothing else of its answer is passed on.
const PASSED = ["content-type", "content-disposition", "content-length"];

const refuse = (status: number, message = problemMessage(status)) =>
  new Response(message, {
    status,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });

/** The browser gets the file from here, never from the API (ADR 0026). Always a download. */
export async function GET(_: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!isUuid(id)) return refuse(404);
  const answer = await requestApi(`/extractions/${id}/document`);
  const status = typeof answer === "number" ? answer : answer.status;
  if (status === 401) {
    const location = signInPath(`/extractions/${id}`);
    return new Response(null, { status: 303, headers: { Location: location } });
  }
  if (status === 413) return refuse(413, "The document is too large to download.");
  if (typeof answer === "number" || !answer.ok) return refuse(status);

  const headers = new Headers({
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
  });
  for (const name of PASSED) {
    const value = answer.headers.get(name);
    if (value) headers.set(name, value);
  }
  // Without this a browser could show the file instead of saving it.
  if (!headers.get("content-disposition")?.startsWith("attachment")) return refuse(502);
  return new Response(answer.body, { headers });
}
