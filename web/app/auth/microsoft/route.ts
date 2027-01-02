import { cookies } from "next/headers";
import { appOrigin, microsoftSignInOn } from "@/lib/config";
import { LINK_NEXT_COOKIE, NEXT_COOKIE, noStore } from "@/lib/microsoft";
import { safeNextPath } from "@/lib/next-path";
import { sessionCookieOptions, signInClient } from "@/lib/supabase";

/** Starts "Sign in with Microsoft" (ADR 0033): Supabase's client puts the PKCE verifier in a
 * cookie, and the browser goes to Supabase, which goes on to Microsoft. */
export async function GET(request: Request) {
  if (!microsoftSignInOn()) return noStore(404, "Not found.");
  let origin: string;
  try {
    origin = appOrigin();
  } catch (error) {
    return noStore(500, (error as Error).message); // names the setting, never its value
  }

  const supabase = await signInClient();
  const { data, error } = await supabase.auth.signInWithOAuth({
    provider: "azure",
    options: { scopes: "email", redirectTo: `${origin}/auth/callback` },
  });
  if (error || !data.url) return noStore(303, null, "/sign-in?error=microsoft");

  const next = safeNextPath(new URL(request.url).searchParams.get("next"));
  const store = await cookies();
  store.set(NEXT_COOKIE, next, { ...sessionCookieOptions(), maxAge: 600 });
  store.delete(LINK_NEXT_COOKIE);
  return noStore(303, null, data.url);
}
