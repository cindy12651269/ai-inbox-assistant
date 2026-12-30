// https://docs.stripe.com/webhooks (verify signatures manually)
import { createHmac } from "node:crypto";

import { isFresh, sameSignature, type Verifier } from "./types.ts";

export const stripe: Verifier = {
  headers: ["stripe-signature"],
  verify: ({ body, header, secret, nowSeconds }) => {
    let timestamp: string | undefined;
    const signatures: string[] = [];
    for (const item of (header("stripe-signature") ?? "").split(",")) {
      const [key, value = ""] = item.split("=", 2);
      if (key === "t") timestamp ??= value;
      // Several while a secret is being rolled. Other schemes, such as v0, count for nothing.
      else if (key === "v1") signatures.push(value);
    }
    if (timestamp === undefined || !/^\d{1,12}$/.test(timestamp)) return false;
    const expected = createHmac("sha256", secret).update(`${timestamp}.`).update(body).digest("hex");
    return signatures.some((given) => sameSignature(expected, given)) && isFresh(Number(timestamp), nowSeconds);
  },
};
