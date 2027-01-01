// The refresh token on disk: one file, readable by its owner only, replaced in one step.
import { randomUUID } from "node:crypto";
import { constants } from "node:fs";
import { type FileHandle, mkdir, open, rename, unlink } from "node:fs/promises";
import { dirname } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

import { SessionError } from "./errors.ts";

/** Longer than a holder can need: two requests of at most 10 seconds (auth.ts). */
const STALE_MS = 30_000;

const isCode = (error: unknown, code: string) => (error as { code?: unknown }).code === code;

/** About the file that has this name now, or null if there is none. */
async function infoOf(file: string) {
  const handle = await open(file, "r").catch(() => null);
  try {
    return (await handle?.stat()) ?? null;
  } finally {
    await handle?.close();
  }
}

export class TokenStore {
  readonly #file: string;
  readonly #staleMs: number;

  constructor(file: string, staleMs = STALE_MS) {
    this.#file = file;
    this.#staleMs = staleMs;
  }

  /** What is checked is the opened file itself, so it cannot be swapped between the check and the read. */
  async read(): Promise<string> {
    // O_NOFOLLOW: a link is refused (ELOOP). Windows has no such flag, and no such modes: there the
    // user's own profile folder protects the file.
    const flags = constants.O_RDONLY | (process.platform === "win32" ? 0 : constants.O_NOFOLLOW);
    const handle = await open(this.#file, flags).catch((error: unknown) => {
      if (isCode(error, "ENOENT")) throw new SessionError("login");
      if (isCode(error, "ELOOP")) throw new SessionError("unsafe");
      throw error;
    });
    try {
      const info = await handle.stat();
      const shared = process.platform !== "win32" && (info.mode & 0o077) !== 0;
      if (!info.isFile() || shared) throw new SessionError("unsafe");
      const token = (await handle.readFile("utf8")).trim();
      if (!token) throw new SessionError("login");
      return token;
    } finally {
      await handle.close();
    }
  }

  /** Written beside the file and renamed, so that a reader never sees half of it. */
  async write(token: string): Promise<void> {
    const draft = `${this.#file}.${randomUUID()}`;
    await mkdir(dirname(this.#file), { recursive: true, mode: 0o700 });
    const handle = await open(draft, "wx", 0o600);
    try {
      await handle.writeFile(token);
      await handle.sync();
      await handle.close();
      await rename(draft, this.#file);
    } catch (error) {
      await handle.close().catch(() => undefined);
      await unlink(draft).catch(() => undefined);
      throw error;
    }
  }

  /** Runs `work` while no other process using this file does. A lock left by a crash is taken over. */
  async locked<T>(work: () => Promise<T>): Promise<T> {
    const lock = `${this.#file}.lock`;
    let held: FileHandle; // open for as long as the lock is ours, so that no other file gets its number
    await mkdir(dirname(this.#file), { recursive: true, mode: 0o700 });
    const giveUp = Date.now() + 2 * this.#staleMs;
    for (;;) {
      try {
        held = await open(lock, "wx", 0o600);
        break;
      } catch (error) {
        if (!isCode(error, "EEXIST")) throw error;
      }
      if (Date.now() > giveUp) throw new SessionError("busy");
      const found = await infoOf(lock);
      if (found !== null && Date.now() - found.mtimeMs > this.#staleMs) await unlink(lock).catch(() => undefined);
      else await sleep(25 + Math.random() * 50);
    }
    try {
      return await work();
    } finally {
      // Another process may have taken it over meanwhile: then it is theirs to remove.
      const [mine, now] = [await held.stat(), await infoOf(lock)];
      if (now?.ino === mine.ino && now.dev === mine.dev) await unlink(lock).catch(() => undefined);
      await held.close();
    }
  }
}
