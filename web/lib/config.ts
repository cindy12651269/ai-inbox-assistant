import "server-only";

/** Where the review API is. Read on the server only: the browser never calls the API. */
export function apiUrl(env: Record<string, string | undefined> = process.env): string {
  const value = env.API_URL?.trim();
  const url = value && URL.canParse(value) ? new URL(value) : null;
  const plain = url && url.pathname === "/" && !url.search && !url.hash && !url.username;
  if (!url || !plain || !["http:", "https:"].includes(url.protocol)) {
    throw new Error("API_URL must be the API's http(s) address, with no path");
  }
  return url.origin;
}

/** The Supabase project that signs reviewers in. Server only, like `API_URL`. Only the
 * publishable key belongs here: a secret or service_role key is refused. */
export function supabaseConfig(env: Record<string, string | undefined> = process.env) {
  const url = env.SUPABASE_URL?.trim().replace(/\/$/, "");
  const key = env.SUPABASE_PUBLISHABLE_KEY?.trim();
  if (!url || !URL.canParse(url) || !key) {
    throw new Error("SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY must be set");
  }
  if (key.startsWith("sb_secret_") || role(key) === "service_role") {
    throw new Error("SUPABASE_PUBLISHABLE_KEY holds a secret key; use the publishable one");
  }
  return { url, key };
}

function role(key: string): string | undefined {
  try {
    return JSON.parse(atob(key.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).role;
  } catch {
    return undefined;
  }
}

/** The "Sign in with Microsoft" button and its two routes (ADR 0033). Off unless asked for. */
export function microsoftSignInOn(env: Record<string, string | undefined> = process.env) {
  return env.MICROSOFT_SIGN_IN?.trim().toLowerCase() === "true";
}

/** "Email me a link" on the sign-in page (ADR 0045). Off unless asked for: Supabase must be able to
 * send the email first. */
export function emailLinkOn(env: Record<string, string | undefined> = process.env) {
  return env.EMAIL_LINK_SIGN_IN?.trim().toLowerCase() === "true";
}

const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"];

/** This site's own address, for the way back from Microsoft or an emailed link. From the setting only, never from the
 * request's `Host` header. */
export function appOrigin(env: Record<string, string | undefined> = process.env): string {
  const value = env.APP_ORIGIN?.trim();
  const url = value && URL.canParse(value) ? new URL(value) : null;
  const bare = url && url.pathname === "/" && !url.search && !url.hash;
  const safe =
    url?.protocol === "https:" || (url?.protocol === "http:" && LOCAL_HOSTS.includes(url.hostname));
  if (!url || !bare || !safe || url.username || url.password) {
    throw new Error("APP_ORIGIN must be this site's https:// address (http only for localhost), with no path");
  }
  return url.origin;
}
