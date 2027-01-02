import "server-only";
import { createHash } from "node:crypto";
import { cookies } from "next/headers";
import { after } from "next/server";
import { appOrigin, emailLinkOn } from "@/lib/config";
import { LINK_NEXT_COOKIE, NEXT_COOKIE } from "@/lib/microsoft";
import { safeNextPath } from "@/lib/next-path";
import { isSessionCookie, sessionCookieOptions, supabaseClient } from "@/lib/supabase";

const LINK_S = 3600; // how long a link works: Supabase's default
const AGAIN_S = 60; // how often Supabase sends one to the same address
const ASKED_COOKIE = "link-asked";

export const SENT =
  "If an account has this address, a link is on its way to it. Open it in this browser within an hour. " +
  "If none comes, wait a minute and ask again, or use your password.";

/** Asks Supabase to email a sign-in link, for an existing account only.
 *
 * The answer must not tell whether the account exists, and Supabase's does: by its status, and by the
 * time it takes to send. So nobody waits for it. The page answers as soon as the request is on its way,
 * with the same words and the same cookies, whatever comes back. */
export async function requestLink(email: string, next: unknown) {
  if (!emailLinkOn()) return { email, message: "Sign-in by link is not available." };
  if (email.length > 254 || !/^[^\s@]+@[^\s@]+$/.test(email)) {
    return { email, message: "Enter your email address." };
  }
  let origin: string;
  try {
    origin = appOrigin();
  } catch (error) {
    console.error(`sign-in link: ${(error as Error).message}`); // names the setting, never its value
    return { email, message: "Sign-in by link is not available." };
  }

  const store = await cookies();
  const options = sessionCookieOptions();
  const sent = { email, message: "", sent: SENT };
  // A second request would replace the verifier that the link already on its way needs.
  const asked = createHash("sha256").update(email.toLowerCase()).digest("base64url");
  if (store.get(ASKED_COOKIE)?.value === asked) return sent;

  let onItsWay = () => {};
  const started = new Promise<void>((resolve) => (onItsWay = resolve));
  let answered = false;
  const supabase = supabaseClient(
    {
      getAll: () => store.getAll().filter(({ name }) => !isSessionCookie(name)),
      setAll: (list) => {
        // After a refusal the library takes its verifier back, which would tell.
        if (!answered) for (const { name, value, options } of list) store.set(name, value, options);
      },
    },
    (...request) => {
      answered = true; // the verifier is stored before the request is made
      onItsWay();
      return fetch(...request);
    },
  );
  const call = supabase.auth
    .signInWithOtp({
      email,
      options: { shouldCreateUser: false, emailRedirectTo: `${origin}/auth/callback` },
    })
    .then(({ error }) => report(error), report);
  after(() => call);
  await Promise.race([started, call]);

  store.set(ASKED_COOKIE, asked, { ...options, maxAge: AGAIN_S });
  store.set(LINK_NEXT_COOKIE, safeNextPath(next), { ...options, maxAge: LINK_S });
  store.delete(NEXT_COOKIE);
  return sent;
}

/** For who runs the server: that Supabase could not send. Never the address or Supabase's words; a
 * refused address is not worth a line. */
function report(error: unknown) {
  if (!error) return;
  const status = (error as { status?: unknown }).status;
  const number = typeof status === "number" ? status : 0;
  if (number === 429 || number < 400 || number >= 500) {
    console.error(`sign-in link: Supabase answered ${number || "nothing"}`);
  }
}
