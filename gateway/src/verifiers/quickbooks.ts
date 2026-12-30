// https://static.developer.intuit.com/output_html/qbo/docs/develop/webhooks/configure-webhooks.html
// HMAC-SHA256 of the raw body with the app's verifier token, in base64. No timestamp.
import { createHmac } from "node:crypto";

import { sameSignature, type Verifier } from "./types.ts";

export const quickbooks: Verifier = {
  headers: ["intuit-signature"],
  verify: ({ body, header, secret }) =>
    sameSignature(createHmac("sha256", secret).update(body).digest("base64"), header("intuit-signature") ?? ""),
};
