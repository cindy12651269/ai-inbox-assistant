import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import type { TestContext } from "node:test";

import { Api } from "../src/api.ts";
import { Panel } from "../src/model.ts";
import { type Saved, Session, type Store } from "../src/session.ts";

export const PASSWORD = "made-up-password-only-for-tests";
export const ANA = "a0a0a0a0-0000-4000-8000-00000000000a";
export const BEN = "b0b0b0b0-0000-4000-8000-00000000000b";
export const DRAFT_ID = "0b0e1a52-5c1e-4c7c-9d7e-1f5a3c9b7d10";

export const PROPOSAL = { title: "Call the supplier", urgency: "high" };

export const draft = (fields: object = {}) => ({
  id: DRAFT_ID,
  subject: "Opening hours",
  status: "pending",
  version: 1,
  body: "Hello Maria,\n\nwe open at nine.",
  original_body: "Hello Maria,\n\nwe open at nine.",
  category: "other",
  urgency: "high",
  guardrail_flags: [] as string[],
  guardrail_reasons: [] as string[],
  cited_passages: [{ id: "p1", source: "hours.md", text: "Open from nine." }],
  reply_subject: "Re: Opening hours",
  message: { sender: "maria@example.com", subject: "Opening hours", body: "When?", received_at: "2027-01-01T09:00:00Z" },
  ...fields,
});

export interface Seen {
  method: string;
  path: string;
  body: Record<string, unknown>;
  authorization: string | undefined;
  /** A body that is not JSON. */
  file?: { type: string; bytes: Buffer };
}
interface Answer {
  status: number;
  body?: unknown;
}

/** chrome.storage.session and the browser's lock, in memory. Several sessions can share it. */
export class MemoryStore implements Store {
  saved: Saved | null = null;
  #last: Promise<unknown> = Promise.resolve();

  read = () => Promise.resolve(this.saved);
  write = (saved: Saved) => {
    this.saved = saved;
    return Promise.resolve();
  };
  clear = () => {
    this.saved = null;
    return Promise.resolve();
  };
  locked = <T>(work: () => Promise<T>): Promise<T> => {
    const mine = this.#last.then(work);
    this.#last = mine.catch(() => undefined);
    return mine;
  };
}

async function bodyOf(request: IncomingMessage): Promise<Pick<Seen, "body" | "file">> {
  const parts: Buffer[] = [];
  for await (const part of request) parts.push(part as Buffer);
  const bytes = Buffer.concat(parts);
  const type = request.headers["content-type"] ?? "";
  if (bytes.length && type !== "application/json") return { body: {}, file: { type, bytes } };
  return { body: bytes.length ? (JSON.parse(bytes.toString()) as Record<string, unknown>) : {} };
}

async function listen(t: TestContext, handle: (seen: Seen) => Answer | Promise<Answer>): Promise<string> {
  const server = createServer((request, response) => {
    void bodyOf(request)
      .then((body) =>
        handle({ method: request.method ?? "", path: request.url ?? "", ...body, authorization: request.headers.authorization }),
      )
      .then((answer) => {
        response.writeHead(answer.status, { "content-type": "application/json" });
        response.end(JSON.stringify(answer.body ?? null));
      });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

/** A stand-in for Supabase Auth (refresh tokens work once) and for the API. */
export async function backend(t: TestContext) {
  const state = {
    user: ANA,
    lasts: 3600,
    renewals: 0,
    /** Answers instead of the usual one, in order, by "GET /drafts" and the like. */
    next: new Map<string, ((seen: Seen) => Answer | Promise<Answer>)[]>(),
    seen: [] as Seen[],
    draft: draft(),
    auth: [] as Seen[],
    valid: new Set<string>(),
    refuseAll: false,
    refresh: "",
  };
  let count = 0;
  const grant = (): Answer => {
    const [access, refresh] = [`access-${++count}`, `refresh-${count}`];
    state.valid = new Set([access]);
    state.refresh = refresh;
    return { status: 200, body: { access_token: access, refresh_token: refresh, expires_in: state.lasts, user: { id: state.user } } };
  };
  const planned = (seen: Seen) => state.next.get(`${seen.method} ${seen.path.split("?")[0] ?? ""}`)?.shift()?.(seen);

  const supabaseUrl = await listen(t, (seen) => {
    state.auth.push(seen);
    const plan = planned(seen);
    if (plan) return plan;
    if (seen.path.endsWith("/logout?scope=local")) return { status: 204 };
    if (seen.path.endsWith("grant_type=password")) {
      return seen.body["password"] === PASSWORD ? grant() : { status: 400 };
    }
    state.renewals++;
    return seen.body["refresh_token"] === state.refresh ? grant() : { status: 400 };
  });
  const apiUrl = await listen(t, (seen) => {
    if (state.refuseAll || !state.valid.has(seen.authorization?.replace("Bearer ", "") ?? "")) return { status: 401 };
    state.seen.push(seen);
    const plan = planned(seen);
    if (plan) return plan;
    if (seen.path.startsWith("/drafts?")) return { status: 200, body: { items: [state.draft], next_cursor: null } };
    if (seen.path === "/screen-summary") {
      return { status: 200, body: seen.method === "GET" ? { read_by: { kind: "outside", name: "OpenAI" } } : PROPOSAL };
    }
    if (seen.path === "/tasks") return { status: 201, body: { id: "t1" } };
    if (seen.method === "POST") {
      const status = seen.path.endsWith("/edit") ? "edited" : "approved";
      state.draft = { ...state.draft, status, version: 2, ...(status === "edited" && { body: String(seen.body["body"]) }) };
      return { status: 200, body: { changed: true, draft: state.draft } };
    }
    return { status: 200, body: state.draft };
  });

  const store = new MemoryStore();
  /** A panel, as in one more window of the same browser. */
  const open = () => {
    const session = new Session({ supabaseUrl, publishableKey: "sb_publishable_test" }, store);
    return { session, panel: new Panel(session, new Api(apiUrl, session), () => undefined) };
  };
  const plan = (call: string, ...answers: ((seen: Seen) => Answer | Promise<Answer>)[]) => state.next.set(call, answers);
  const posts = () => state.seen.filter((seen) => seen.method === "POST");
  return { state, store, open, plan, posts };
}

/** Signed in, with the draft on the screen. */
export async function reading(t: TestContext, fields: object = {}) {
  const fake = await backend(t);
  fake.state.draft = draft(fields);
  const { session, panel } = fake.open();
  await panel.signIn("ana@example.com", PASSWORD);
  await panel.read(DRAFT_ID);
  return { ...fake, session, panel };
}
