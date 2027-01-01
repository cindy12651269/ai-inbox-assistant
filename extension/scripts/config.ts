// The settings of a build. They end up in the extension's files, so none may be a secret, and an
// error never quotes a value.
export interface Config {
  apiUrl: string;
  /** The web app, for the link to a draft. */
  webUrl: string;
  supabaseUrl: string;
  /** The key the web app uses too. Public by design; a secret one is refused. */
  publishableKey: string;
}

export class ConfigError extends Error {}

type Env = Readonly<Record<string, string | undefined>>;

const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"];

/** https, or http on this machine only: the sign-in is sent to these addresses. A `*` in a host
 * would become a wildcard permission. */
function origin(env: Env, name: string): string {
  const url = URL.parse(env[name]?.trim() ?? "");
  const safe = url?.protocol === "https:" || (url?.protocol === "http:" && LOCAL_HOSTS.includes(url.hostname));
  const bare = url?.pathname === "/" && !url.search && !url.hash && !url.username && !url.password;
  if (url === null || !safe || !bare || !/^[a-z0-9.:[\]-]+$/.test(url.host)) {
    throw new ConfigError(`${name} must be an https address (http only for localhost), with no path`);
  }
  return url.origin;
}

function role(key: string): unknown {
  try {
    const claims: unknown = JSON.parse(Buffer.from(key.split(".")[1] ?? "", "base64url").toString());
    return (claims as { role?: unknown } | null)?.role;
  } catch {
    return undefined;
  }
}

function publishableKey(env: Env): string {
  const key = env["SUPABASE_PUBLISHABLE_KEY"]?.trim() ?? "";
  if (key.startsWith("sb_secret_") || role(key) === "service_role") {
    throw new ConfigError("SUPABASE_PUBLISHABLE_KEY holds a secret key; use the publishable one");
  }
  // Nothing else is known to be public, so nothing else is built in.
  if (!/^sb_publishable_[\w-]+$/.test(key) && role(key) !== "anon") {
    throw new ConfigError("SUPABASE_PUBLISHABLE_KEY is not set to a publishable key");
  }
  return key;
}

export function loadConfig(env: Env): Config {
  return {
    apiUrl: origin(env, "API_URL"),
    webUrl: origin(env, "WEB_URL"),
    supabaseUrl: origin(env, "SUPABASE_URL"),
    publishableKey: publishableKey(env),
  };
}
