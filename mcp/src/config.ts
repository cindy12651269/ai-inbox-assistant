// Settings come from the environment. None of them is a secret, and an error never quotes a value.
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";

export interface Config {
  apiUrl: string;
  /** The web app, for the address of a draft. */
  webUrl: string;
  supabaseUrl: string;
  /** The key the web app uses too. Public by design; a secret one is refused. */
  publishableKey: string;
  /** Holds the refresh token and nothing else. */
  sessionFile: string;
}

export class ConfigError extends Error {}

type Env = Readonly<Record<string, string | undefined>>;

const LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"];

/** https, or http on this machine only: the sign-in is sent to these addresses. */
function origin(env: Env, name: string): string {
  const url = URL.parse(env[name]?.trim() ?? "");
  const safe = url?.protocol === "https:" || (url?.protocol === "http:" && LOCAL_HOSTS.includes(url.hostname));
  const bare = url?.pathname === "/" && !url.search && !url.hash && !url.username && !url.password;
  if (url === null || !safe || !bare) {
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
  if (!/^[\x21-\x7e]+$/.test(key)) throw new ConfigError("SUPABASE_PUBLISHABLE_KEY is not set");
  if (key.startsWith("sb_secret_") || role(key) === "service_role") {
    throw new ConfigError("SUPABASE_PUBLISHABLE_KEY holds a secret key; use the publishable one");
  }
  return key;
}

export function loadConfig(env: Env, home: string = homedir()): Config {
  const supabaseUrl = origin(env, "SUPABASE_URL");
  // One file for each project, so that a token is never sent to another project's address.
  const project = createHash("sha256").update(supabaseUrl).digest("hex").slice(0, 16);
  return {
    apiUrl: origin(env, "API_URL"),
    webUrl: origin(env, "WEB_URL"),
    supabaseUrl,
    publishableKey: publishableKey(env),
    sessionFile: join(home, ".config", "ai-inbox-mcp", `session-${project}`),
  };
}
