import { NextRequest } from "next/server";
import { createHash } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const jar = new Map<string, string>();
const written = new Map<string, Record<string, unknown>>();

vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => (jar.has(name) ? { name, value: jar.get(name)! } : undefined),
    getAll: () => [...jar].map(([name, value]) => ({ name, value })),
    set: (name: string, value: string, options: Record<string, unknown>) => {
      if (value) jar.set(name, value);
      else jar.delete(name);
      written.set(name, options);
    },
    delete: (name: string) => jar.delete(name),
  }),
}));

import { GET as callback } from "@/app/auth/callback/route";
import { GET as start } from "@/app/auth/microsoft/route";
import { appOrigin } from "@/lib/config";
import { safeNextPath } from "@/lib/next-path";
import { proxy } from "@/proxy";

const SUPABASE = "https://proj.supabase.test";
const ORIGIN = "https://inbox.example.com";
const SESSION = "sb-proj-auth-token";
const VERIFIER = `${SESSION}-code-verifier`;

const calls: { url: string; body: Record<string, string> }[] = [];
let answer: () => Response;
let logged: ReturnType<typeof vi.spyOn>[];

beforeEach(() => {
  jar.clear();
  written.clear();
  calls.length = 0;
  answer = () =>
    Response.json({
      access_token: "token-of-ms",
      refresh_token: "refresh-of-ms",
      token_type: "bearer",
      expires_in: 3600,
      user: { id: "ms" },
    });
  vi.stubEnv("SUPABASE_URL", SUPABASE);
  vi.stubEnv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test");
  vi.stubEnv("MICROSOFT_SIGN_IN", "true");
  vi.stubEnv("APP_ORIGIN", ORIGIN);
  vi.stubGlobal("fetch", async (url: string | URL, init: RequestInit = {}) => {
    calls.push({ url: String(url), body: JSON.parse(String(init.body ?? "{}")) });
    return answer();
  });
  logged = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
    vi.spyOn(console, level),
  );
});
afterEach(() => {
  logged.forEach((spy) => spy.mockRestore());
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

// The request's own host is not this site's address: it must not be used.
const begin = (query = "") => start(new Request(`http://attacker.test/auth/microsoft${query}`));
const back = (query: string) => callback(new Request(`${ORIGIN}/auth/callback${query}`));
const verifierCookies = () => [...jar.keys()].filter((name) => name.endsWith("code-verifier"));
const output = () => JSON.stringify(logged.flatMap((spy) => spy.mock.calls));

describe("the start", () => {
  it("goes to Supabase with PKCE, keeps the verifier and next in HttpOnly cookies", async () => {
    const response = await begin("?next=%2Fmessages%2F7");
    expect(response.status).toBe(303);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    const to = new URL(response.headers.get("Location")!);
    expect(to.origin + to.pathname).toBe(`${SUPABASE}/auth/v1/authorize`);
    expect(to.searchParams.get("provider")).toBe("azure");
    expect(to.searchParams.get("scopes")).toBe("email");
    expect(to.searchParams.get("redirect_to")).toBe(`${ORIGIN}/auth/callback`);
    expect(to.searchParams.get("code_challenge_method")).toBe("s256");
    expect(jar.get("ms-next")).toBe("/messages/7");
    for (const name of [VERIFIER, "ms-next"]) {
      expect(written.get(name)).toMatchObject({ httpOnly: true, sameSite: "lax" });
    }
  });

  it.each(["https://evil.example.com", "//evil.example.com", "/auth/microsoft", "//["])(
    "does not keep %s as next",
    async (next) => {
      await begin(`?next=${encodeURIComponent(next)}`);
      expect(jar.get("ms-next")).toBe("/");
    },
  );

  it.each(["", "http://inbox.example.com", `${ORIGIN}/app`, "https://u:p@inbox.example.com", "x"])(
    "is an error that names APP_ORIGIN when it is %s",
    async (value) => {
      vi.stubEnv("APP_ORIGIN", value);
      const response = await begin();
      expect(response.status).toBe(500);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
      expect(await response.text()).toContain("APP_ORIGIN");
      expect(jar.size).toBe(0);
    },
  );

  it.each(["http://localhost:3000", "http://127.0.0.1:3100", `${ORIGIN}/`])(
    "takes %s",
    (value) => expect(appOrigin({ APP_ORIGIN: value })).toBe(value.replace(/\/$/, "")),
  );

  it.each([undefined, "", "false"])("and the callback are 404 with the button %s", async (value) => {
    vi.stubEnv("MICROSOFT_SIGN_IN", value);
    for (const response of [await begin(), await back("?code=abc")]) {
      expect(response.status).toBe(404);
      expect(response.headers.get("Cache-Control")).toBe("no-store");
    }
    expect(jar.size).toBe(0);
    expect(calls).toEqual([]);
  });
});

describe("the callback", () => {
  it("exchanges the code with this browser's verifier and goes to next", async () => {
    const started = await begin("?next=%2Fusage");
    const challenge = new URL(started.headers.get("Location")!).searchParams.get("code_challenge");

    const response = await back("?code=one-time-code");
    expect(response.headers.get("Location")).toBe("/usage");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(calls[0].url).toContain("grant_type=pkce");
    expect(calls[0].body.auth_code).toBe("one-time-code");
    const sent = createHash("sha256").update(calls[0].body.code_verifier).digest("base64url");
    expect(sent).toBe(challenge);
    expect(written.get(SESSION)).toMatchObject({ httpOnly: true, sameSite: "lax" });
    expect(verifierCookies()).toEqual([]);
    expect(jar.has("ms-next")).toBe(false);
  });

  it("checks next again on the way back", async () => {
    await begin();
    jar.set("ms-next", "//evil.example.com");
    expect((await back("?code=c")).headers.get("Location")).toBe("/");
  });

  const failures: [string, string, () => void][] = [
    ["no code", "", () => {}],
    ["an error", "?error=access_denied&error_description=secret+text", () => {}],
    ["an error beside a code", "?code=one-time-code&error_code=signup_disabled", () => {}],
    ["no verifier", "?code=one-time-code", () => verifierCookies().forEach((n) => jar.delete(n))],
    [
      "a refused exchange",
      "?code=one-time-code",
      () => (answer = () => Response.json({ code: "x", msg: "secret text" }, { status: 400 })),
    ],
    [
      "an unreachable Supabase",
      "?code=one-time-code",
      () =>
        (answer = () => {
          throw new Error("secret text one-time-code");
        }),
    ],
  ];

  it.each(failures)("with %s says one thing and changes no session", async (_, query, arrange) => {
    await begin("?next=%2Fusage");
    jar.set(SESSION, "the-session-there-already");
    arrange();
    const response = await back(query);
    expect(response.headers.get("Location")).toBe("/sign-in?error=microsoft#");
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(jar.get(SESSION)).toBe("the-session-there-already");
    expect([...jar.keys()]).toEqual([SESSION]); // the verifier and next are gone
    expect(output()).not.toMatch(/one-time-code|secret text/);
  });
});

describe("the callback with a session already there", () => {
  // A real, expired session: a client that reads it would try to refresh it.
  const expired = `base64-${Buffer.from(
    JSON.stringify({
      access_token: "old",
      refresh_token: "old-refresh",
      token_type: "bearer",
      expires_at: 1,
      user: { id: "before" },
    }),
  ).toString("base64url")}`;

  it("does not refresh, remove or log it when the sign-in fails", async () => {
    await begin();
    jar.set(SESSION, expired);
    calls.length = 0;
    answer = () => Response.json({ code: "x", msg: "secret text" }, { status: 400 });
    await back("?code=one-time-code");
    await new Promise((resolve) => setTimeout(resolve, 20)); // the library's own background work
    expect(calls.map((c) => new URL(c.url).search)).toEqual(["?grant_type=pkce"]);
    expect(jar.get(SESSION)).toBe(expired);
    expect(output()).toBe("[]");
  });

  it("replaces it, leftover chunks included, when the sign-in works", async () => {
    await begin();
    jar.set(`${SESSION}.0`, expired.slice(0, 20));
    jar.set(`${SESSION}.1`, expired.slice(20));
    calls.length = 0;
    await back("?code=one-time-code");
    expect(calls).toHaveLength(1);
    expect([...jar.keys()]).toEqual([SESSION]);
  });

  it("is not read by the start either", async () => {
    jar.set(SESSION, expired);
    await begin();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(calls).toEqual([]);
    expect(jar.get(SESSION)).toBe(expired);
  });
});

describe("the proxy on the callback", () => {
  const through = (path: string) =>
    proxy(
      new NextRequest(`https://inbox.example.com${path}`, {
        // An expired session, which any other path would refresh.
        headers: {
          cookie: `${SESSION}=base64-${Buffer.from(
            JSON.stringify({ access_token: "a", refresh_token: "r", expires_at: 1 }),
          ).toString("base64url")}`,
        },
      }),
    );

  it("keeps the code out of x-path and leaves the session alone", async () => {
    const response = await through("/auth/callback?code=one-time-code");
    expect(response.headers.get("x-middleware-request-x-path")).toBe("/auth/callback");
    expect(response.cookies.getAll()).toEqual([]);
    expect(calls).toEqual([]);
  });

  // Supabase falls back to its Site URL when it does not allow the callback address.
  it("keeps a code out of x-path on any path", async () => {
    const response = await through("/?code=one-time-code&a=1");
    expect(response.headers.get("x-middleware-request-x-path")).toBe("/?a=1");
  });

  it("keeps the query of other paths", async () => {
    const response = await through("/audit?action=x");
    expect(response.headers.get("x-middleware-request-x-path")).toBe("/audit?action=x");
  });

  it("and no next path leads into the sign-in routes", () => {
    expect(safeNextPath("/auth/callback?code=c")).toBe("/");
  });
});
