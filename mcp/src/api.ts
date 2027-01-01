// The only way to the data: four calls to the FastAPI backend, as the signed-in person.
import * as z from "zod/v4";

import type { Session } from "./auth.ts";
import { ApiError, SessionError } from "./errors.ts";

const TIMEOUT_MS = 30_000;

const Page = z.object({
  items: z.array(
    z.object({
      id: z.uuid(),
      sender: z.string(),
      subject: z.string(),
      received_at: z.string(),
      triage_status: z.string(),
      draft: z
        .object({ id: z.uuid(), status: z.string(), urgency: z.string(), guardrail_flags: z.array(z.string()) })
        .nullable(),
    }),
  ),
  next_cursor: z.string().nullable(),
});

const Draft = z.object({
  id: z.uuid(),
  status: z.string(),
  version: z.int(),
  body: z.string(),
  category: z.string(),
  urgency: z.string(),
  guardrail_flags: z.array(z.string()),
  cited_passages: z.array(z.object({ source: z.string().nullish(), text: z.string().nullish() })),
  reply_subject: z.string(),
  message: z.object({ sender: z.string(), subject: z.string(), body: z.string(), received_at: z.string() }),
});
export type Draft = z.infer<typeof Draft>;

const Passages = z.object({ passages: z.array(z.object({ source: z.string(), text: z.string() })) });
const Review = z.object({ changed: z.boolean() });

export class Api {
  readonly #base: string;
  readonly #session: Session;

  constructor(base: string, session: Session) {
    this.#base = base;
    this.#session = session;
  }

  searchMessages(query: string | undefined, limit: number) {
    const params = new URLSearchParams({ limit: String(limit), ...(query === undefined ? {} : { q: query }) });
    return this.#call(Page, "GET", `/messages?${params.toString()}`);
  }

  getDraft(id: string) {
    return this.#call(Draft, "GET", `/drafts/${encodeURIComponent(id)}`);
  }

  /** The endpoint the web app uses. No flag is acknowledged from here, and it does not send. */
  approveDraft(id: string, version: number) {
    const body = { expected_version: version, acknowledged_flags: [], via: "mcp" };
    return this.#call(Review, "POST", `/drafts/${encodeURIComponent(id)}/approve`, body);
  }

  queryKnowledgeBase(query: string, limit: number) {
    return this.#call(Passages, "POST", "/kb/query", { query, limit });
  }

  async #call<T>(shape: z.ZodType<T>, method: "GET" | "POST", path: string, body?: object): Promise<T> {
    let { status, answer } = await this.#send(method, path, body);
    // A 401 comes before anything is done, so asking once more with a new token is safe.
    if (status === 401) ({ status, answer } = await this.#send(method, path, body));
    if (status === 401) throw new SessionError("login");
    if (status !== 200) throw new ApiError(status);
    const found = shape.safeParse(answer);
    if (!found.success) throw new ApiError(500);
    return found.data;
  }

  async #send(method: string, path: string, body?: object): Promise<{ status: number; answer: unknown }> {
    const token = await this.#session.token();
    try {
      const response = await fetch(this.#base + path, {
        method,
        headers: { authorization: `Bearer ${token}`, ...(body && { "content-type": "application/json" }) },
        ...(body && { body: JSON.stringify(body) }),
        redirect: "error",
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      if (response.status === 401) this.#session.forget(token);
      return { status: response.status, answer: await response.json().catch(() => null) };
    } catch {
      throw new ApiError(0);
    }
  }
}
