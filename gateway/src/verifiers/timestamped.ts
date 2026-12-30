// HMAC-SHA256, in hex, of `<timestamp>.<raw body>`, with the timestamp in a header of its own.
import { createHmac } from "node:crypto";

import { isFresh, sameSignature, type Verifier } from "./types.ts";

export function timestamped(
  signatureHeader: string,
  timestampHeader: string,
  /** The header's value in seconds, or null if it is not one the scheme allows. */
  seconds: (value: string) => number | null,
): Verifier {
  return {
    headers: [signatureHeader, timestampHeader],
    verify: ({ body, header, secret, nowSeconds }) => {
      const timestamp = header(timestampHeader) ?? "";
      const at = seconds(timestamp);
      if (at === null) return false;
      const expected = createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
      return sameSignature(expected, header(signatureHeader) ?? "") && isFresh(at, nowSeconds);
    },
  };
}
