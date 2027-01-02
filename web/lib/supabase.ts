import "server-only";
import { createServerClient, type CookieMethodsServer } from "@supabase/ssr";
import { cookies } from "next/headers";
import { supabaseConfig } from "@/lib/config";

/** Scripts cannot read the session (ADR 0026). */
export const sessionCookieOptions = () => ({
  httpOnly: true,
  sameSite: "lax" as const,
  secure: process.env.NODE_ENV === "production",
  path: "/",
});

export const isSessionCookie = (name: string) => /^sb-.+-auth-token(\.\d+)?$/.test(name);

/** The PKCE verifiers of a sign-in under way. `isSessionCookie` does not match them. */
export const isVerifierCookie = (name: string) => /^sb-.+-code-verifier(\.\d+)?$/.test(name);

/** A client for one request. Never share one: it holds that request's session. */
export function supabaseClient(methods: CookieMethodsServer, fetcher?: typeof fetch) {
  const { url, key } = supabaseConfig();
  return createServerClient(url, key, {
    cookieOptions: sessionCookieOptions(),
    cookies: methods,
    ...(fetcher ? { global: { fetch: fetcher } } : {}),
  });
}

/** For the two routes of "Sign in with Microsoft". It does not see the session that is already
 * there: a client that does loads it, and may refresh it, remove it or print Supabase's error.
 * `written` collects the names of the cookies it set. */
export async function signInClient(written = new Set<string>()) {
  const store = await cookies();
  return supabaseClient({
    getAll: () => store.getAll().filter(({ name }) => !isSessionCookie(name)),
    setAll: (list) => {
      for (const { name, value, options } of list) {
        store.set(name, value, options);
        if (value) written.add(name);
      }
    },
  });
}

/** For Server Components and Server Actions. */
export async function requestClient() {
  const store = await cookies();
  return supabaseClient({
    getAll: () => store.getAll(),
    setAll: (list) => {
      try {
        for (const { name, value, options } of list) store.set(name, value, options);
      } catch {
        // A Server Component cannot set cookies. proxy.ts has refreshed them already.
      }
    },
  });
}
