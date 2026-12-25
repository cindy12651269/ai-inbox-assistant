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
