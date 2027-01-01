import { createServer as createHttpServer, type IncomingMessage } from "node:http";
import { mkdtemp, rm } from "node:fs/promises";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { Client, type ClientCapabilities, InMemoryTransport } from "@modelcontextprotocol/client";
import { serveStdio } from "@modelcontextprotocol/server/stdio";

import { Api } from "../src/api.ts";
import { Session } from "../src/auth.ts";
import { type Config, loadConfig } from "../src/config.ts";
import { bodyHash, createServer } from "../src/server.ts";
import { TokenStore } from "../src/store.ts";

export const DRAFT_ID = "0b0e1a52-5c1e-4c7c-9d7e-1f5a3c9b7d10";
export const WEB = "http://localhost:3000";
export const PASSWORD = "made-up-password-only-for-tests";
export const BODY = "Hello Maria,\n\nwe open at nine.\n\nKind regards";

export const draft = (fields: object = {}) => ({
  id: DRAFT_ID,
  status: "pending",
  version: 1,
  body: BODY,
  category: "other",
  urgency: "normal",
  guardrail_flags: [] as string[],
  cited_passages: [{ id: "p1", source: "hours.md", text: "Open from nine." }],
  reply_subject: "Re: Opening hours",
  message: { sender: "maria@example.com", subject: "Opening hours", body: "When do you open?", received_at: "2027-01-01T09:00:00Z" },
  ...fields,
});

export interface Seen {
  method: string;
  path: string;
  body: unknown;
  authorization: string | undefined;
}

async function bodyOf(request: IncomingMessage): Promise<unknown> {
  const parts: Buffer[] = [];
  for await (const part of request) parts.push(part as Buffer);
  const text = Buffer.concat(parts).toString();
  return text ? JSON.parse(text) : undefined;
}

async function listen(
  t: TestContext,
  handle: (seen: Seen) => { status: number; body?: unknown; headers?: Record<string, string>; delayMs?: number },
): Promise<string> {
  const server = createHttpServer((request, response) => {
    void bodyOf(request).then((body) => {
      const { method = "", url = "", headers } = request;
      const answer = handle({ method, path: url, body, authorization: headers.authorization });
      setTimeout(() => {
        response.writeHead(answer.status, { "content-type": "application/json", ...answer.headers });
        response.end(JSON.stringify(answer.body ?? null));
      }, answer.delayMs ?? 0);
    });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

/** Supabase Auth, as strict as the real one: a refresh token works once, and then never again. */
export async function fakeAuth(t: TestContext) {
  const state = { refresh: "refresh-0", renewals: 0, lifetime: 3600, status: 0, delayMs: 0, seen: [] as Seen[] };
  const url = await listen(t, (seen) => {
    state.seen.push(seen);
    const body = seen.body as { email?: string; password?: string; refresh_token?: string };
    if (state.status) return { status: state.status, body: { msg: "token=secret-detail" } };
    const byPassword = seen.path.endsWith("grant_type=password");
    const good = byPassword ? body.password === PASSWORD : body.refresh_token === state.refresh;
    if (!good) return { status: 400, body: { error_code: "refresh_token_already_used" } };
    state.renewals += 1;
    state.refresh = `refresh-${state.renewals}`;
    return {
      status: 200,
      delayMs: state.delayMs,
      body: { access_token: `access-${state.renewals}`, refresh_token: state.refresh, expires_in: state.lifetime },
    };
  });
  return { url, state };
}

export type Handler = (seen: Seen) => { status: number; body?: unknown; headers?: Record<string, string> };

/** The FastAPI backend: one draft, which an approval changes. `override` answers first. */
export async function fakeApi(t: TestContext, current: ReturnType<typeof draft> = draft()) {
  const state = { draft: current, seen: [] as Seen[], override: null as ((seen: Seen) => ReturnType<Handler> | null) | null };
  const url = await listen(t, (seen) => {
    state.seen.push(seen);
    const other = state.override?.(seen);
    if (other) return other;
    const { method, path } = seen;
    if (method === "GET" && path === `/drafts/${DRAFT_ID}`) return { status: 200, body: state.draft };
    if (method === "POST" && path === `/drafts/${DRAFT_ID}/approve`) {
      if ((seen.body as { expected_version: number }).expected_version !== state.draft.version) return { status: 409 };
      state.draft = { ...state.draft, status: "approved", version: state.draft.version + 1 };
      return { status: 200, body: { changed: true, draft: state.draft } };
    }
    return { status: 404, body: { detail: "not found" } };
  });
  const approvals = () => state.seen.filter((s) => s.method === "POST" && s.path.startsWith("/drafts"));
  return { url, state, approvals };
}

export async function home(t: TestContext): Promise<string> {
  const folder = await mkdtemp(join(tmpdir(), "ai-inbox-mcp-"));
  t.after(() => rm(folder, { recursive: true, force: true }));
  return folder;
}

export const env = (apiUrl: string, supabaseUrl: string) => ({
  API_URL: apiUrl,
  WEB_URL: WEB,
  SUPABASE_URL: supabaseUrl,
  SUPABASE_PUBLISHABLE_KEY: "sb_publishable_test",
});

export async function signedIn(t: TestContext, apiUrl = "http://127.0.0.1:9") {
  const auth = await fakeAuth(t);
  const config: Config = loadConfig(env(apiUrl, auth.url), await home(t));
  await new TokenStore(config.sessionFile).write(auth.state.refresh);
  return { auth, config };
}

export type Era = "legacy" | "2026-07-28";
export interface Asked {
  message: string;
}

/** A client connected to the real server over memory. `answer` is what the person does. */
export async function connect(
  t: TestContext,
  api: { url: string },
  options: { era?: Era; elicitation?: ClientCapabilities["elicitation"] | null; answer?: (asked: Asked) => object | Promise<object> } = {},
) {
  const { era = "legacy", elicitation = { form: {} }, answer = () => ({ action: "cancel" }) } = options;
  const { auth, config } = await signedIn(t, api.url);
  const asked: Asked[] = [];
  const log: object[] = [];
  const [near, far] = InMemoryTransport.createLinkedPair();
  const handle = serveStdio(
    () =>
      createServer({
        api: new Api(config.apiUrl, new Session(config)),
        webUrl: config.webUrl,
        log: (line) => {
          log.push(line);
        },
      }),
    { transport: far },
  );
  const client = new Client(
    { name: "test", version: "0" },
    {
      capabilities: elicitation === null ? {} : { elicitation },
      versionNegotiation: { mode: era === "legacy" ? "legacy" : { pin: era } },
    },
  );
  if (elicitation !== null) {
    client.setRequestHandler("elicitation/create", async (request) => {
      const params = request.params as unknown as Asked;
      asked.push(params);
      return (await answer(params)) as { action: "accept" };
    });
  }
  await client.connect(near);
  t.after(async () => {
    await client.close();
    await handle.close();
  });
  const call = async (name: string, args: Record<string, unknown> = {}) => {
    const result = await client.callTool({ name, arguments: args });
    const text = result.content.map((c) => (c.type === "text" ? c.text : "")).join("\n");
    return { text, failed: result.isError === true };
  };
  return { client, call, asked, log, auth, config };
}

/** What approve_draft takes, as get_draft gives it. */
export const approval = (fields: object = {}) => ({ draft_id: DRAFT_ID, version: 1, body_sha256: bodyHash(BODY), ...fields });
