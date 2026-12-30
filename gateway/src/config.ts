// Settings come from the environment. An error names the setting and never its value.
import { PROVIDERS, type Provider } from "./providers.ts";

export interface EnabledProvider {
  provider: Provider;
  secret: string;
  publicUrl: string;
  /** Where its requests go: the configured upstream and a configured path. */
  target: URL;
}

export interface Config {
  port: number;
  providers: readonly EnabledProvider[];
}

export class ConfigError extends Error {}

type Env = Readonly<Record<string, string | undefined>>;

/** Empty or blank counts as unset, as in the API. */
function read(env: Env, name: string): string | undefined {
  return env[name]?.trim() || undefined;
}

function upstreamUrl(env: Env): URL {
  const name = "GATEWAY_UPSTREAM_URL";
  const value = read(env, name);
  if (value === undefined) throw new ConfigError(`${name} is not set`);
  const url = URL.parse(value);
  const bare =
    url !== null &&
    (url.protocol === "http:" || url.protocol === "https:") &&
    !url.username &&
    !url.password &&
    url.pathname === "/" &&
    !url.search &&
    !url.hash;
  if (!bare) throw new ConfigError(`${name} must be an http or https address with no path, query or credentials`);
  return url;
}

function port(env: Env): number {
  const value = read(env, "GATEWAY_PORT") ?? "8080";
  const found = Number(value);
  if (!/^\d+$/.test(value) || found > 65535) throw new ConfigError("GATEWAY_PORT must be a port number");
  return found;
}

/** Kept as written: it is signed character for character. */
function publicUrl(env: Env, name: string): string {
  const value = read(env, name) as string;
  const url = URL.parse(value);
  const whole = /^https?:\/\/[^\s#]+$/i.test(value) && url !== null && !url.username && !url.password;
  if (!whole) throw new ConfigError(`${name} must be an http or https URL with no credentials or fragment`);
  return value;
}

/** Plain segments only, so that a path cannot name another host or climb out of itself. */
const UPSTREAM_PATH = /^(\/[A-Za-z0-9_-]+)+$/;

function enable(env: Env, provider: Provider, upstream: URL): EnabledProvider | null {
  const names = [provider.secretSetting];
  if (provider.publicUrlSetting !== undefined) names.push(provider.publicUrlSetting);
  if ("setting" in provider.upstream) names.push(provider.upstream.setting);
  const set = names.filter((name) => read(env, name) !== undefined);
  // A fixed path needs no setting, so the secret alone decides.
  if (set.length === 0) return null;
  const missing = names.filter((name) => !set.includes(name));
  if (missing.length > 0) {
    throw new ConfigError(`${provider.name} is half configured: set ${missing.join(" and ")}, or unset ${set.join(" and ")}`);
  }
  const path = "path" in provider.upstream ? provider.upstream.path : (read(env, provider.upstream.setting) as string);
  if (!UPSTREAM_PATH.test(path)) {
    throw new ConfigError(`the upstream path of ${provider.name} must be a path such as /intake/form`);
  }
  return {
    provider,
    secret: read(env, provider.secretSetting) as string,
    publicUrl: provider.publicUrlSetting === undefined ? "" : publicUrl(env, provider.publicUrlSetting),
    target: new URL(path, upstream),
  };
}

export function loadConfig(env: Env, providers: readonly Provider[] = PROVIDERS): Config {
  const upstream = upstreamUrl(env);
  return {
    port: port(env),
    providers: providers.flatMap((provider) => enable(env, provider, upstream) ?? []),
  };
}
