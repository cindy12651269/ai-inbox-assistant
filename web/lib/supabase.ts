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

/** A client for one request. Never share one: it holds that request's session. */
export function supabaseClient(methods: CookieMethodsServer) {
  const { url, key } = supabaseConfig();
  return createServerClient(url, key, {
    cookieOptions: sessionCookieOptions(),
    cookies: methods,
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
