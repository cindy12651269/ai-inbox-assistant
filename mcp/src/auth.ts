// Supabase sign-in over its REST API. The access token lives in this process's memory only.
import * as z from "zod/v4";

import type { Config } from "./config.ts";
import { SessionError } from "./errors.ts";
import { TokenStore } from "./store.ts";

const TIMEOUT_MS = 10_000;
/** Renewed this long before it ends, so that it does not end on the way. */
const EARLY_MS = 60_000;

const Tokens = z.object({
  access_token: z.string().min(1),
  refresh_token: z.string().min(1),
  expires_in: z.number().positive(),
});
type Tokens = z.infer<typeof Tokens>;
type Supabase = Pick<Config, "supabaseUrl" | "publishableKey">;

async function grant(config: Supabase, type: "password" | "refresh_token", body: object): Promise<Tokens> {
  let response: Response;
  let answer: unknown;
  try {
    response = await fetch(`${config.supabaseUrl}/auth/v1/token?grant_type=${type}`, {
      method: "POST",
      headers: { "content-type": "application/json", apikey: config.publishableKey },
      body: JSON.stringify(body),
      redirect: "error",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    answer = await response.json().catch(() => null);
  } catch {
    throw new SessionError("unavailable");
  }
  const refused = response.status >= 400 && response.status < 500 && ![408, 429].includes(response.status);
  if (refused) throw new SessionError(type === "password" ? "refused" : "login");
  const tokens = Tokens.safeParse(answer);
  if (!response.ok || !tokens.success) throw new SessionError("unavailable");
  return tokens.data;
}

/** Signs in once and keeps the refresh token. */
export async function signIn(config: Config, email: string, password: string): Promise<void> {
  const { refresh_token } = await grant(config, "password", { email, password });
  const store = new TokenStore(config.sessionFile);
  await store.locked(() => store.write(refresh_token));
}

export class Session {
  readonly #config: Supabase;
  readonly #store: TokenStore;
  #access: { token: string; until: number } | null = null;
  #renewing: Promise<string> | null = null;

  constructor(config: Config, store = new TokenStore(config.sessionFile)) {
    this.#config = config;
    this.#store = store;
  }

  /** An access token that is still good. Calls at the same moment share one renewal. */
  async token(): Promise<string> {
    if (this.#access !== null && Date.now() < this.#access.until) return this.#access.token;
    this.#renewing ??= this.#renew().finally(() => {
      this.#renewing = null;
    });
    return this.#renewing;
  }

  /** The API refused this token: do not use it again. */
  forget(token: string): void {
    if (this.#access?.token === token) this.#access = null;
  }

  /** Supabase gives a new refresh token each time and ends the session if an old one comes back, so
   * only one process at a time reads, renews and writes. */
  async #renew(): Promise<string> {
    const tokens = await this.#store.locked(async () => {
      const saved = await this.#store.read();
      const renewed = await grant(this.#config, "refresh_token", { refresh_token: saved }).catch(async (error: unknown) => {
        // A lock can be lost (a computer that slept). If the file has moved on, its token is the good one.
        const now = error instanceof SessionError && error.reason === "login" ? await this.#store.read() : saved;
        if (now === saved) throw error;
        return grant(this.#config, "refresh_token", { refresh_token: now });
      });
      await this.#store.write(renewed.refresh_token);
      return renewed;
    });
    this.#access = { token: tokens.access_token, until: Date.now() + tokens.expires_in * 1000 - EARLY_MS };
    return tokens.access_token;
  }
}
