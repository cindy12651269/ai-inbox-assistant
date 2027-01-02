import { randomUUID } from "node:crypto";

import express, { type ErrorRequestHandler, type Express, type RequestHandler } from "express";

import type { Config, EnabledProvider } from "./config.ts";
import { forward } from "./forward.ts";
import { MAX_BODY_BYTES, rateLimiter, UPSTREAM_TIMEOUT_MS } from "./limits.ts";

/** All that is ever logged: never a body, a header, a secret, a path or an address. */
export interface LogEntry {
  requestId: string;
  provider: string;
  status: number;
  durationMs: number;
}

export interface Options {
  log?: (entry: LogEntry) => void;
  nowSeconds?: () => number;
  upstreamTimeoutMs?: number;
  limiter?: ReturnType<typeof rateLimiter>;
}

export function createApp(config: Config, options: Options = {}): Express {
  const {
    log = (entry) => {
      console.log(JSON.stringify(entry));
    },
    nowSeconds = () => Math.floor(Date.now() / 1000),
    upstreamTimeoutMs = UPSTREAM_TIMEOUT_MS,
    limiter = rateLimiter(),
  } = options;

  const app = express();
  app.disable("x-powered-by");
  app.set("case sensitive routing", true);
  app.set("strict routing", true);

  app.get("/health", (_request, response) => {
    response.json({ status: "ok" });
  });

  app.use((_request, response, next) => {
    const started = performance.now();
    response.locals["requestId"] = randomUUID(); // ours: a client's is not taken
    response.once("close", () => {
      log({
        requestId: response.locals["requestId"] as string,
        provider: (response.locals["provider"] as string | undefined) ?? "none",
        status: response.statusCode,
        durationMs: Math.round(performance.now() - started),
      });
    });
    next();
  });

  // Compressed bodies are refused (415): what is verified must be what arrived.
  const rawBody = (limit = MAX_BODY_BYTES) => express.raw({ type: () => true, limit, inflate: false });

  const admit = (name: string): RequestHandler => (request, response, next) => {
    response.locals["provider"] = name;
    if (request.method !== "POST") {
      response.set("Allow", "POST").status(405).json({ error: "only POST is accepted" });
      return;
    }
    const wait = limiter.take(request.socket.remoteAddress ?? "");
    if (wait > 0) {
      response.set("Retry-After", String(wait)).status(429).json({ error: "too many requests" });
      return;
    }
    next();
  };

  const relay = ({ provider, secret, publicUrl, target }: EnabledProvider): RequestHandler => {
    return async (request, response) => {
      const body = Buffer.isBuffer(request.body) ? request.body : Buffer.alloc(0);
      const signed = provider.verifier.verify({
        body,
        header: (name) => request.get(name),
        secret,
        publicUrl,
        nowSeconds: nowSeconds(),
      });
      if (!signed) {
        response.status(400).json({ error: "the signature is missing, wrong or too old" });
        return;
      }
      const headers: Record<string, string> = { "x-request-id": response.locals["requestId"] as string };
      for (const name of ["content-type", ...provider.verifier.headers]) {
        const value = request.get(name);
        if (value !== undefined) headers[name] = value;
      }
      const answer = await forward(target, body, headers, upstreamTimeoutMs);
      if (answer.contentType !== null) response.set("Content-Type", answer.contentType);
      response.status(answer.status).send(answer.body);
    };
  };

  // A provider that is off has no route, so it answers 404 like any unknown path.
  for (const enabled of config.providers) {
    const readRaw = rawBody(enabled.provider.maxBodyBytes);
    app.all(enabled.provider.route, admit(enabled.provider.name), readRaw, relay(enabled));
  }

  app.use((_request, response) => {
    response.status(404).json({ error: "not found" });
  });

  // The default handler prints the error, which could quote the request.
  const refuse: ErrorRequestHandler = (error: unknown, _request, response, _next) => {
    const status = (error as { status?: unknown }).status;
    const known = typeof status === "number" && status >= 400 && status < 500;
    response.status(known ? status : 500).json({ error: known ? "the request was refused" : "gateway error" });
  };
  app.use(refuse);

  return app;
}
