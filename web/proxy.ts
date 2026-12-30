import { type NextRequest, NextResponse } from "next/server";
import { contentSecurityPolicy } from "@/lib/csp";
import { isSessionCookie, supabaseClient } from "@/lib/supabase";

/** The path and query that `next` may come back to. Never a sign-in code: not the callback's
 * query, and not `code` elsewhere, where Supabase sends it when it does not allow the callback. */
function pathForNext({ nextUrl }: NextRequest) {
  const { pathname, search, searchParams } = nextUrl;
  if (pathname.startsWith("/auth/callback")) return pathname;
  if (!searchParams.has("code")) return pathname + search;
  const rest = new URLSearchParams(searchParams);
  rest.delete("code");
  return rest.size ? `${pathname}?${rest}` : pathname;
}

/** Headers and cookie refresh only. It is not the access check: the API is (ADR 0026). */
export async function proxy(request: NextRequest) {
  const nonce = btoa(crypto.randomUUID());
  const csp = contentSecurityPolicy(nonce, process.env.NODE_ENV === "development");

  // The sign-in's callback: its query holds a one-time code, and it must not touch a session.
  const callback = request.nextUrl.pathname.startsWith("/auth/callback");

  const refreshed: { name: string; value: string; options: object }[] = [];
  const cacheHeaders: Record<string, string> = {};
  if (!callback && request.cookies.getAll().some(({ name }) => isSessionCookie(name))) {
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
  headers.set("x-path", pathForNext(request));
  headers.set("Content-Security-Policy", csp);

  const response = NextResponse.next({ request: { headers } });
  for (const { name, value, options } of refreshed) response.cookies.set(name, value, options);
  for (const [name, value] of Object.entries(cacheHeaders)) response.headers.set(name, value);
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
