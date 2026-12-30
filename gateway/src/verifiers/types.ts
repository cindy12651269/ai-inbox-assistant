import { timingSafeEqual } from "node:crypto";

export interface SignedRequest {
  /** The bytes as they arrived. */
  body: Buffer;
  header: (name: string) => string | undefined;
  secret: string;
  /** The configured public URL, for schemes that sign it. Never taken from the request. */
  publicUrl: string;
  nowSeconds: number;
}

export interface Verifier {
  /** The headers the scheme reads, lower case. They are forwarded unchanged. */
  headers: readonly string[];
  verify: (request: SignedRequest) => boolean;
}

export const TOLERANCE_SECONDS = 300;

/** In time that does not depend on where the two differ. Only the length can be learned. */
export function sameSignature(expected: string, given: string): boolean {
  const a = Buffer.from(expected);
  const b = Buffer.from(given);
  return a.length === b.length && timingSafeEqual(a, b);
}

/** Whether `seconds` is within the tolerance of now, on either side. */
export function isFresh(seconds: number, nowSeconds: number): boolean {
  return Math.abs(nowSeconds - seconds) <= TOLERANCE_SECONDS;
}
