import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const jar = new Map<string, string>();
const written = new Map<string, Record<string, unknown>>();
const later: (() => unknown)[] = [];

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
vi.mock("next/server", async (original) => ({
  ...(await original<typeof import("next/server")>()),
  after: (work: () => unknown) => later.push(work),
}));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect ${to}`);
  },
}));

import { signIn } from "@/app/sign-in/actions";
import { GET as callback } from "@/app/auth/callback/route";
import { GET as microsoft } from "@/app/auth/microsoft/route";
import { SENT } from "@/lib/email-link";

const ORIGIN = "https://inbox.example.com";
const SESSION = "sb-proj-auth-token";
const KNOWN = "ana@example.com";

type Call = { url: URL; body: Record<string, unknown> };
const calls: Call[] = [];
let answer: (call: Call) => Response | Promise<Response>;
let logged: ReturnType<typeof vi.spyOn>[];

const refused = (status: number, code: string) => () =>
  Response.json({ code: status, error_code: code, msg: `secret text ${KNOWN}` }, { status });

beforeEach(() => {
  jar.clear();
  written.clear();
  calls.length = later.length = 0;
  answer = () => Response.json({});
  vi.stubEnv("SUPABASE_URL", "https://proj.supabase.test");
  vi.stubEnv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test");
  vi.stubEnv("EMAIL_LINK_SIGN_IN", "true");
  vi.stubEnv("MICROSOFT_SIGN_IN", "");
  vi.stubEnv("APP_ORIGIN", ORIGIN);
  vi.stubGlobal("fetch", async (url: string | URL, init: RequestInit = {}) => {
    calls.push({ url: new URL(String(url)), body: JSON.parse(String(init.body ?? "{}")) });
    return answer(calls.at(-1)!);
  });
  logged = (["log", "info", "warn", "error", "debug"] as const).map((level) =>
    vi.spyOn(console, level).mockImplementation(() => {}),
  );
});
afterEach(() => {
  logged.forEach((spy) => spy.mockRestore());
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const output = () => JSON.stringify(logged.flatMap((spy) => spy.mock.calls));
const settled = () => Promise.all(later.map((work) => work()));
const verifiers = () => [...jar.keys()].filter((name) => name.endsWith("code-verifier"));

function ask(email = KNOWN, next = "/usage") {
  const form = new FormData();
  for (const [name, value] of Object.entries({ email, next, how: "link" })) form.set(name, value);
  return signIn({ email: "", message: "" }, form);
}

describe("asking for a link", () => {
  it("asks for an existing account only, with PKCE and our callback", async () => {
    expect(await ask()).toEqual({ email: KNOWN, message: "", sent: SENT });
    const [{ url, body }] = calls;
    expect(url.pathname).toBe("/auth/v1/otp");
    expect(url.searchParams.get("redirect_to")).toBe(`${ORIGIN}/auth/callback`);
    expect(body).toMatchObject({ email: KNOWN, create_user: false, code_challenge_method: "s256" });
    expect(body.code_challenge).toBeTruthy();
    expect(jar.get("link-next")).toBe("/usage");
    for (const name of [...verifiers(), "link-next", "link-asked"]) {
      expect(written.get(name)).toMatchObject({ httpOnly: true, sameSite: "lax" });
    }
    expect([...jar.values()].join()).not.toContain(KNOWN);
  });

  const outcomes: [string, () => Response | Promise<Response>][] = [
    ["an unknown address", refused(422, "otp_disabled")],
    ["sign-ups that are closed", refused(422, "signup_disabled")],
    ["a second link within a minute", refused(429, "over_email_send_rate_limit")],
    ["an email that cannot be sent", refused(500, "unexpected_failure")],
    ["an unreachable Supabase", () => Promise.reject(new Error(`secret text ${KNOWN}`))],
  ];

  it.each(outcomes)("looks the same for %s as for a known one", async (_, outcome) => {
    const known = await ask();
    await settled();
    const cookies = [...jar.keys()].map((name) => name.replace(/-flow-[\w-]+?-code/, "-flow-X-code"));
    jar.clear();
    answer = outcome;
    expect(await ask()).toEqual(known);
    await settled();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(
      [...jar.keys()].map((name) => name.replace(/-flow-[\w-]+?-code/, "-flow-X-code")),
    ).toEqual(cookies);
    expect(output()).not.toMatch(/secret text|@/);
  });

  it("does not wait for Supabase, whose time would tell", async () => {
    let release = () => {};
    answer = () => new Promise((resolve) => (release = () => resolve(Response.json({}))));
    expect((await ask()).sent).toBe(SENT);
    release();
    await settled();
  });

  it("keeps the verifier of a link on its way when it is asked for twice", async () => {
    await ask();
    const before = new Map(jar);
    expect((await ask(KNOWN.toUpperCase())).sent).toBe(SENT);
    expect(calls).toHaveLength(1);
    expect(jar).toEqual(before);
    await ask("other@example.com"); // a corrected address is asked for at once
    expect(calls).toHaveLength(2);
  });

  it.each(["", "ana", "ana@", "a b@example.com", `${"a".repeat(250)}@example.com`])(
    "asks for an address when it gets %s",
    async (email) => {
      expect((await ask(email)).message).toBe("Enter your email address.");
      expect(calls).toEqual([]);
    },
  );

  it.each([
    ["EMAIL_LINK_SIGN_IN", ""],
    ["APP_ORIGIN", "http://inbox.example.com"],
  ])("is not available with %s=%s", async (name, value) => {
    vi.stubEnv(name, value);
    expect(await ask()).toEqual({ email: KNOWN, message: "Sign-in by link is not available." });
    expect(calls).toEqual([]);
    expect(jar.size).toBe(0);
  });

  it("does not keep another site as next", async () => {
    await ask(KNOWN, "//evil.example.com");
    expect(jar.get("link-next")).toBe("/");
  });

  it("says to the operator, in numbers, that no email left", async () => {
    answer = refused(500, "unexpected_failure");
    await ask();
    await settled();
    expect(output()).toContain("sign-in link: Supabase answered 500");
  });
});

describe("the way back from a link", () => {
  const back = (query: string) => callback(new Request(`${ORIGIN}/auth/callback${query}`));
  const session = () =>
    Response.json({
      ...{ access_token: "t", refresh_token: "r", token_type: "bearer", expires_in: 3600 },
      user: { id: "ana" },
    });

  it("signs in with this browser's verifier and goes to next", async () => {
    await ask();
    answer = session;
    const response = await back("?code=one-time-code");
    expect(response.headers.get("Location")).toBe("/usage");
    expect(calls.at(-1)!.url.search).toContain("grant_type=pkce");
    expect(calls.at(-1)!.body.auth_code).toBe("one-time-code");
    expect([...jar.keys()].sort()).toEqual(["link-asked", SESSION]);
  });

  it("refuses a link opened in another browser, without asking Supabase", async () => {
    const response = await back("?code=one-time-code");
    expect(response.headers.get("Location")).toBe("/sign-in?error=link#");
    expect(calls).toEqual([]);
    expect(jar.size).toBe(0);
  });

  it("refuses a code that does not belong to this browser's verifier, and keeps the session", async () => {
    await ask();
    jar.set(SESSION, "the-session-there-already");
    answer = refused(400, "bad_code_verifier");
    const response = await back("?code=someone-elses-code");
    expect(response.headers.get("Location")).toBe("/sign-in?error=link#");
    expect(jar.get(SESSION)).toBe("the-session-there-already");
    expect(verifiers()).toEqual([]);
    expect(output()).not.toMatch(/someone-elses-code|secret text/);
  });

  it("refuses an expired link", async () => {
    await ask();
    calls.length = 0;
    const response = await back("?error=access_denied&error_code=otp_expired");
    expect(response.headers.get("Location")).toBe("/sign-in?error=link#");
    expect(calls).toEqual([]);
  });

  it("checks next again", async () => {
    await ask();
    jar.set("link-next", "//evil.example.com");
    answer = session;
    expect((await back("?code=c")).headers.get("Location")).toBe("/");
  });

  it("belongs to the sign-in that was started last", async () => {
    vi.stubEnv("MICROSOFT_SIGN_IN", "true");
    await ask();
    await microsoft(new Request(`${ORIGIN}/auth/microsoft?next=%2Ftasks`));
    expect(jar.has("link-next")).toBe(false);
    expect((await back("?error=x")).headers.get("Location")).toBe("/sign-in?error=microsoft#");
    await microsoft(new Request(`${ORIGIN}/auth/microsoft`));
    await ask("other@example.com");
    expect(jar.has("ms-next")).toBe(false);
  });
});
