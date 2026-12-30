// A fake API and a gateway in front of it, both on loopback. All secrets are made up.
import { createHmac } from "node:crypto";
import { once } from "node:events";
import { createServer, request as httpRequest, type IncomingHttpHeaders, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import type { TestContext } from "node:test";

import { createApp, type LogEntry, type Options } from "../src/app.ts";
import { loadConfig } from "../src/config.ts";

export interface Received {
  method: string;
  url: string;
  headers: IncomingHttpHeaders;
  body: Buffer;
}

export interface FakeApi {
  url: string;
  received: Received[];
  answer: { status: number; body: string; headers: Record<string, string>; delayMs: number };
}

async function listen(t: TestContext, server: Server): Promise<string> {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}

export async function fakeApi(t: TestContext): Promise<FakeApi> {
  const api: FakeApi = {
    url: "",
    received: [],
    answer: { status: 200, body: '{"result":"ok"}', headers: { "content-type": "application/json" }, delayMs: 0 },
  };
  const server = createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => {
      api.received.push({
        method: request.method ?? "",
        url: request.url ?? "",
        headers: request.headers,
        body: Buffer.concat(chunks),
      });
      setTimeout(() => {
        response.writeHead(api.answer.status, api.answer.headers).end(api.answer.body);
      }, api.answer.delayMs).unref();
    });
  });
  api.url = await listen(t, server);
  return api;
}

export interface Gateway {
  url: string;
  logs: LogEntry[];
}

export async function gateway(t: TestContext, env: Record<string, string>, options: Options = {}): Promise<Gateway> {
  const logs: LogEntry[] = [];
  const app = createApp(loadConfig(env), { log: (entry) => logs.push(entry), ...options });
  return { url: await listen(t, createServer(app)), logs };
}

export interface Reply {
  status: number;
  headers: IncomingHttpHeaders;
  body: string;
}

/** `node:http`, not `fetch`: the headers sent are exactly those given (and Host, Content-Length). */
export function send(
  url: string,
  body: Buffer | string = "",
  headers: Record<string, string> = {},
  method = "POST",
): Promise<Reply> {
  return new Promise((resolve, reject) => {
    const sent = httpRequest(url, { method, headers }, (response) => {
      const chunks: Buffer[] = [];
      response.on("data", (chunk: Buffer) => chunks.push(chunk));
      response.on("end", () => {
        resolve({
          status: response.statusCode ?? 0,
          headers: response.headers,
          body: Buffer.concat(chunks).toString(),
        });
      });
    });
    sent.on("error", reject);
    sent.end(body);
  });
}

export function hmac(algorithm: "sha1" | "sha256", secret: string, ...parts: (string | Buffer)[]) {
  const mac = createHmac(algorithm, secret);
  for (const part of parts) mac.update(part);
  return mac;
}

export const now = (): number => Math.floor(Date.now() / 1000);

export const STRIPE_SECRET = "whsec_test_only";

export function stripeHeader(body: Buffer | string, at = now(), secret = STRIPE_SECRET): string {
  return `t=${at},v1=${hmac("sha256", secret, `${at}.`, body).digest("hex")}`;
}

export const stripeEnv = (api: FakeApi): Record<string, string> => ({
  GATEWAY_UPSTREAM_URL: api.url,
  STRIPE_WEBHOOK_SECRET: STRIPE_SECRET,
});
