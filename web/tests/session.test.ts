import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const jar = new Map<string, string>();
const written = new Map<string, Record<string, unknown>>();
const requestHeaders = new Map<string, string>();

vi.mock("next/headers", () => ({
  cookies: async () => ({
    getAll: () => [...jar].map(([name, value]) => ({ name, value })),
    set: (name: string, value: string, options: Record<string, unknown>) => {
      if (value) jar.set(name, value);
      else jar.delete(name);
      written.set(name, options);
    },
    delete: (name: string) => jar.delete(name),
  }),
  headers: async () => ({ get: (name: string) => requestHeaders.get(name) ?? null }),
}));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect:${to}`);
  },
}));

import { signIn, signOut } from "@/app/sign-in/actions";
import { signUp } from "@/app/sign-up/actions";
import { callApi, read } from "@/lib/api";
import { supabaseConfig } from "@/lib/config";
import { proxy } from "@/proxy";

const SUPABASE = "https://proj.supabase.test";
const API = "http://api.test";
const COOKIE = "sb-proj-auth-token";

function session(user: string, secondsLeft = 3600) {
  return {
    access_token: `token-of-${user}`,
    refresh_token: `refresh-of-${user}`,
    token_type: "bearer",
    expires_in: secondsLeft,
    expires_at: Math.floor(Date.now() / 1000) + secondsLeft,
    user: { id: user },
  };
}
const cookieFor = (user: string, secondsLeft?: number) =>
  "base64-" + Buffer.from(JSON.stringify(session(user, secondsLeft))).toString("base64url");

const calls: { url: string; init: RequestInit }[] = [];
let answer: (url: string) => Response;

beforeEach(() => {
  jar.clear();
  written.clear();
  requestHeaders.clear();
  calls.length = 0;
  answer = () => Response.json({});
  vi.stubEnv("SUPABASE_URL", SUPABASE);
  vi.stubEnv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test");
  vi.stubEnv("API_URL", API);
  vi.stubGlobal("fetch", async (url: string | URL, init: RequestInit = {}) => {
    calls.push({ url: String(url), init });
    return answer(String(url));
  });
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const bearer = (call: { init: RequestInit }) => new Headers(call.init.headers).get("Authorization");

function form(fields: Record<string, string>) {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) data.set(name, value);
  return data;
}

describe("API calls", () => {
  it("send each request's own token and are never cached", async () => {
    for (const user of ["ana", "ben"]) {
      jar.set(COOKIE, cookieFor(user));
      await callApi("/me");
    }
    expect(calls.map(bearer)).toEqual(["Bearer token-of-ana", "Bearer token-of-ben"]);
    expect(calls.map((c) => c.init.cache)).toEqual(["no-store", "no-store"]);
    expect(calls[0].url).toBe(`${API}/me`);
  });

  it("are not made without a session, and a page goes to sign-in and back", async () => {
    requestHeaders.set("x-path", "/messages/7");
    await expect(read("/me")).rejects.toThrow("redirect:/sign-in?next=%2Fmessages%2F7");
    expect(calls).toEqual([]);
  });

  it.each([
    [401, "redirect:/sign-in"],
    [403, "does not belong to an organization"],
    [503, "cannot be reached"],
  ])("handle a %i from the API", async (status, expected) => {
    jar.set(COOKIE, cookieFor("ana"));
    answer = () => new Response("{}", { status });
    const outcome = await read("/me").then(
      (r) => (r.ok ? "ok" : r.message),
      (error: Error) => error.message,
    );
    expect(outcome).toContain(expected);
  });
});

describe("sign-in", () => {
  it("keeps the session in HttpOnly, SameSite=Lax cookies and goes to next", async () => {
    vi.stubEnv("NODE_ENV", "production");
    answer = () => Response.json(session("ana"));
    const attempt = signIn(
      { email: "", message: "" },
      form({ email: "ana@example.com", password: "pw", next: "/messages" }),
    );
    await expect(attempt).rejects.toThrow("redirect:/messages");
    expect(jar.has(COOKIE)).toBe(true);
    expect(written.get(COOKIE)).toMatchObject({ httpOnly: true, sameSite: "lax", secure: true });
  });

  it.each([
    [400, "not right"],
    [500, "not available"],
  ])("answers a %i with its own words and keeps only the email", async (status, expected) => {
    answer = () => Response.json({ error_code: "x", msg: "supabase says" }, { status });
    const state = await signIn(
      { email: "", message: "" },
      form({ email: "ana@example.com", password: "pw" }),
    );
    expect(state.email).toBe("ana@example.com");
    expect(state.message).toContain(expected);
    expect(JSON.stringify(state)).not.toMatch(/pw|supabase says/);
    expect(jar.size).toBe(0);
  });

  it.each([204, 500])("sign-out ends this session only, even on a %i", async (status) => {
    jar.set(COOKIE, cookieFor("ana"));
    jar.set("other", "kept");
    answer = () => new Response(null, { status });
    await expect(signOut()).rejects.toThrow("redirect:/sign-in");
    expect([...jar.keys()]).toEqual(["other"]);
    expect(calls[0].url).toContain("/auth/v1/logout?scope=local");
  });
});

describe("sign-up", () => {
  const attempt = (password = "long-enough-pw") =>
    signUp({ email: "", message: "" }, form({ email: "ana@example.com", password }));

  it("keeps the session in the same cookies as sign-in and goes to the inbox", async () => {
    vi.stubEnv("NODE_ENV", "production");
    answer = () => Response.json(session("ana"));
    await expect(attempt()).rejects.toThrow("redirect:/");
    expect(calls[0].url).toContain("/auth/v1/signup");
    expect(written.get(COOKIE)).toMatchObject({ httpOnly: true, sameSite: "lax", secure: true });
  });

  it("says that they are not signed in when Supabase wants the address confirmed", async () => {
    answer = () => Response.json({ id: "ana", email: "ana@example.com" });
    const state = await attempt();
    expect(state.message).toContain("not signed in yet");
    expect(jar.has(COOKIE)).toBe(false);
  });

  it.each([
    [422, "signup_disabled", "turned off"],
    [422, "user_already_exists", "could not be created"],
    [422, "weak_password", "could not be created"],
    [429, "over_request_rate_limit", "not available"],
    [500, "unexpected_failure", "not available"],
  ])("answers %i %s with its own words and logs nothing", async (status, code, expected) => {
    const logged = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
      vi.spyOn(console, level),
    );
    answer = () =>
      Response.json(
        { code, error_code: code, msg: "supabase says" },
        { status, headers: { "x-sb-error-code": code } },
      );
    const state = await attempt();
    expect(state.message).toContain(expected);
    expect(state.email).toBe("ana@example.com");
    expect(JSON.stringify(state)).not.toMatch(/long-enough-pw|supabase says|already registered/);
    const lines = JSON.stringify(logged.flatMap((spy) => spy.mock.calls));
    expect(lines).not.toMatch(/ana@example\.com|long-enough-pw/);
    logged.forEach((spy) => spy.mockRestore());
  });

  it("does not ask Supabase about a short password", async () => {
    expect((await attempt("short")).message).toContain("at least 8");
    expect(calls).toEqual([]);
  });
});

describe("proxy", () => {
  const request = (cookie: string) =>
    new NextRequest("http://localhost/messages", { headers: { cookie: `${COOKIE}=${cookie}` } });

  it("refreshes an expiring session into HttpOnly cookies that are not cached", async () => {
    answer = () => Response.json(session("ana-again"));
    const response = await proxy(request(cookieFor("ana", 10)));
    expect(calls[0].url).toContain("grant_type=refresh_token");
    expect(response.cookies.get(COOKIE)).toMatchObject({ httpOnly: true, sameSite: "lax" });
    expect(response.headers.get("Cache-Control")).toContain("no-store");
    // The page behind this request sees the new session.
    expect(response.headers.get("x-middleware-request-cookie")).toContain(
      response.cookies.get(COOKIE)!.value,
    );
  });

  it("leaves a fresh session alone", async () => {
    const response = await proxy(request(cookieFor("ana")));
    expect(calls).toEqual([]);
    expect(response.cookies.getAll()).toEqual([]);
  });
});

describe("supabaseConfig", () => {
  const serviceRole = `x.${Buffer.from('{"role":"service_role"}').toString("base64url")}.x`;
  it.each(["sb_secret_abc", serviceRole])("refuses the secret key %s", (key) => {
    expect(() =>
      supabaseConfig({ SUPABASE_URL: SUPABASE, SUPABASE_PUBLISHABLE_KEY: key }),
    ).toThrow("secret key");
  });
});
