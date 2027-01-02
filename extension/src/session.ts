// Supabase sign-in over its REST API. The tokens live in chrome.storage.session only: in memory,
// for this extension's own pages, and gone when the browser closes.
import type { Config } from "../scripts/config.ts";

const TIMEOUT_MS = 10_000;
/** Renewed this long before it ends, so that it does not end on the way. */
const EARLY_MS = 60_000;
export const KEY = "session";

/** `ended`: the person did not sign out, so a panel may keep the text they typed. */
export type Saved =
  | { kind: "active"; user: string; access: string; refresh: string; until: number }
  | { kind: "ended"; user: string };

export interface Store {
  read(): Promise<Saved | null>;
  write(saved: Saved): Promise<void>;
  clear(): Promise<void>;
  /** One at a time, over every window's panel. */
  locked<T>(work: () => Promise<T>): Promise<T>;
}

const SAYS = {
  "signed-out": "You are signed out.",
  ended: "Your sign-in has ended. Sign in again.",
  refused: "The email or the password is wrong, or this account cannot sign in with a password.",
  unavailable: "The sign-in service cannot be reached. Try again later.",
} as const;

export class SessionError extends Error {
  readonly reason: keyof typeof SAYS;

  constructor(reason: keyof typeof SAYS) {
    super(SAYS[reason]);
    this.reason = reason;
  }
}

export type Supabase = Pick<Config, "supabaseUrl" | "publishableKey">;

export class Session {
  readonly #config: Supabase;
  readonly #store: Store;
  #renewing: Promise<string> | null = null;

  constructor(config: Supabase, store: Store) {
    this.#config = config;
    this.#store = store;
  }

  async signIn(email: string, password: string): Promise<Saved> {
    return this.#store.locked(async () => {
      const saved = await this.#grant("password", { email, password });
      await this.#store.write(saved);
      return saved;
    });
  }

  /** Clears first, so that it holds even if nothing answers. */
  async signOut(): Promise<void> {
    const saved = await this.#store.read();
    await this.#store.clear();
    // Once more in turn: a renewal may have been writing at that moment.
    await this.#store.locked(() => this.#store.clear());
    if (saved?.kind !== "active") return;
    // The server forgets this session too, if it can be told.
    await this.#post("logout?scope=local", {}, saved.access).catch(() => undefined);
  }

  /** An access token that is still good. Calls at the same moment share one renewal. `refused`: a
   * token the API did not take, which is not given out again. */
  async token(refused?: string): Promise<string> {
    const saved = await this.#store.read();
    const good = goodToken(saved, refused);
    if (good !== null) return good;
    this.#renewing ??= this.#renew(refused).finally(() => {
      this.#renewing = null;
    });
    return this.#renewing;
  }

  /** The API refuses even a new token. */
  async end(token: string): Promise<void> {
    await this.#store.locked(async () => {
      const saved = await this.#store.read();
      if (saved?.kind === "active" && saved.access === token) {
        await this.#store.write({ kind: "ended", user: saved.user });
      }
    });
  }

  /** Supabase gives a new refresh token each time and ends the session if an old one comes back, so
   * only one panel at a time reads, renews and writes. */
  #renew(refused?: string): Promise<string> {
    return this.#store.locked(async () => {
      const saved = await this.#store.read();
      const good = goodToken(saved, refused);
      if (good !== null) return good; // another panel was faster
      if (saved === null) throw new SessionError("signed-out");
      if (saved.kind === "ended") throw new SessionError("ended");
      let renewed: Saved & { kind: "active" };
      try {
        renewed = await this.#grant("refresh_token", { refresh_token: saved.refresh });
      } catch (error) {
        if (error instanceof SessionError && error.reason === "ended" && (await this.#store.read()) !== null) {
          await this.#store.write({ kind: "ended", user: saved.user });
        }
        throw error;
      }
      // Signed out while Supabase answered: nothing may bring the session back.
      if ((await this.#store.read()) === null) throw new SessionError("signed-out");
      await this.#store.write(renewed);
      return renewed.access;
    });
  }

  async #grant(type: "password" | "refresh_token", body: object): Promise<Saved & { kind: "active" }> {
    let response: Response;
    let answer: unknown;
    try {
      response = await this.#post(`token?grant_type=${type}`, body);
      answer = await response.json().catch(() => null);
    } catch {
      throw new SessionError("unavailable");
    }
    const refused = response.status >= 400 && response.status < 500 && ![408, 429].includes(response.status);
    if (refused) throw new SessionError(type === "password" ? "refused" : "ended");
    const tokens = answer as {
      access_token?: unknown;
      refresh_token?: unknown;
      expires_in?: unknown;
      user?: { id?: unknown };
    } | null;
    const [access, refresh, lasts, user] = [tokens?.access_token, tokens?.refresh_token, tokens?.expires_in, tokens?.user?.id];
    if (!response.ok || !isText(access) || !isText(refresh) || !isText(user) || typeof lasts !== "number") {
      throw new SessionError("unavailable");
    }
    return { kind: "active", user, access, refresh, until: Date.now() + lasts * 1000 - EARLY_MS };
  }

  #post(path: string, body: object, token?: string): Promise<Response> {
    return fetch(`${this.#config.supabaseUrl}/auth/v1/${path}`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        apikey: this.#config.publishableKey,
        ...(token !== undefined && { authorization: `Bearer ${token}` }),
      },
      body: JSON.stringify(body),
      ...PRIVATE,
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  }
}

/** No cookie is sent, nothing is kept on disk, and a token never follows a redirect. */
export const PRIVATE = { credentials: "omit", cache: "no-store", redirect: "error" } as const;

const isText = (value: unknown): value is string => typeof value === "string" && value !== "";

const goodToken = (saved: Saved | null, refused?: string): string | null =>
  saved?.kind === "active" && saved.access !== refused && Date.now() < saved.until ? saved.access : null;
