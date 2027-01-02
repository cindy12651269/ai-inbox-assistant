// Limits of one gateway process. They are not shared between several.

export const MAX_BODY_BYTES = 256_000; // the API's own limit on /billing/webhook
export const MAX_CALL_BYTES = 1_000_000; // the API's own limit on /voice/vapi: a report repeats the whole call
export const HEADERS_TIMEOUT_MS = 10_000;
export const REQUEST_TIMEOUT_MS = 15_000; // to receive the whole request
export const UPSTREAM_TIMEOUT_MS = 10_000;
export const RATE_LIMIT = 300; // requests per client address in each window
export const RATE_WINDOW_MS = 60_000;
const MAX_TRACKED_ADDRESSES = 10_000;

/** A fixed window, in memory. `take` answers 0, or the seconds to wait. */
export function rateLimiter(limit = RATE_LIMIT, windowMs = RATE_WINDOW_MS, now: () => number = Date.now) {
  const seen = new Map<string, number>();
  let ends = 0;
  return {
    take(address: string): number {
      const time = now();
      if (time >= ends) {
        seen.clear();
        ends = time + windowMs;
      }
      const count = (seen.get(address) ?? 0) + 1;
      // A full table refuses new addresses until the window ends, rather than growing.
      if (count > limit || (count === 1 && seen.size >= MAX_TRACKED_ADDRESSES)) {
        return Math.ceil((ends - time) / 1000);
      }
      seen.set(address, count);
      return 0;
    },
  };
}
