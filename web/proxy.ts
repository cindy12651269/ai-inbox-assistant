import { type NextRequest, NextResponse } from "next/server";
import { contentSecurityPolicy } from "@/lib/csp";
import { isSessionCookie, supabaseClient } from "@/lib/supabase";

/** Headers and cookie refresh only. It is not the access check: the API is (ADR 0026). */
export async function proxy(request: NextRequest) {
  const nonce = btoa(crypto.randomUUID());
  const csp = contentSecurityPolicy(nonce, process.env.NODE_ENV === "development");

  const refreshed: { name: string; value: string; options: object }[] = [];
  const cacheHeaders: Record<string, string> = {};
  if (request.cookies.getAll().some(({ name }) => isSessionCookie(name))) {
    const supabase = supabaseClient({
      getAll: () => request.cookies.getAll(),
      setAll: (list, headers) => {
        for (const cookie of list) {
          request.cookies.set(cookie.name, cookie.value); // for this request's pages
          refreshed.push(cookie);
        }
        Object.assign(cacheHeaders, headers);
      },
    });
    await supabase.auth.getSession(); // refreshes a session that is about to expire
  }

  // Next.js reads the nonce from the request's policy and puts it on its own scripts.
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("x-path", request.nextUrl.pathname + request.nextUrl.search);
  headers.set("Content-Security-Policy", csp);

  const response = NextResponse.next({ request: { headers } });
  for (const { name, value, options } of refreshed) response.cookies.set(name, value, options);
  for (const [name, value] of Object.entries(cacheHeaders)) response.headers.set(name, value);
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
