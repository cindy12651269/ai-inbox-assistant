import { cookies } from "next/headers";
import { microsoftSignInOn } from "@/lib/config";
import { NEXT_COOKIE, noStore } from "@/lib/microsoft";
import { safeNextPath } from "@/lib/next-path";
import { isSessionCookie, isVerifierCookie, signInClient } from "@/lib/supabase";

/** The way back from Supabase. Every failure looks the same, changes no session and logs nothing:
 * not the code, and not Supabase's text. */
export async function GET(request: Request) {
  if (!microsoftSignInOn()) return noStore(404, "Not found.");
  const query = new URL(request.url).searchParams;
  const store = await cookies();
  const next = safeNextPath(store.get(NEXT_COOKIE)?.value);
  const verifiers = () => store.getAll().filter(({ name }) => isVerifierCookie(name));

  const code = query.get("code");
  const refused = ["error", "error_code", "error_description"].some((name) => query.has(name));
  const before = store.getAll().filter(({ name }) => isSessionCookie(name));
  const written = new Set<string>();
  let signedIn = false;
  if (code && !refused && verifiers().length > 0) {
    try {
      const supabase = await signInClient(written);
      signedIn = !(await supabase.auth.exchangeCodeForSession(code)).error;
    } catch {
      // Said below, like every other failure.
    }
  }

  // The client did not see the old session, so what the new one did not overwrite goes here.
  if (signedIn) for (const { name } of before) if (!written.has(name)) store.delete(name);
  // The library removes a used verifier only after a success.
  for (const { name } of verifiers()) store.delete(name);
  store.delete(NEXT_COOKIE);
  // The "#" drops a fragment that Supabase may have put its error text in.
  return noStore(303, null, signedIn ? next : "/sign-in?error=microsoft#");
}
