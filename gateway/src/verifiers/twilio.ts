// https://www.twilio.com/docs/usage/webhooks/webhooks-security
// The string that is signed is as in Twilio's own library (twilio-node, src/webhooks/webhooks.ts):
// the URL, then each form field's name and value, by name. No timestamp.
// Only the Auth Token with HMAC-SHA1 and form bodies. Not: shared keys, or JSON with bodySHA256.
import { createHmac } from "node:crypto";

import { sameSignature, type Verifier } from "./types.ts";

/** Twilio may sign an address with or without its port, so both are tried, as its library does. */
function portVariants(url: string): string[] {
  const parts = /^(https?):\/\/([^/?#]+)(.*)$/i.exec(url);
  if (!parts) return [url];
  const [, scheme = "", authority = "", rest = ""] = parts;
  const host = authority.replace(/:\d+$/, "");
  const port = scheme.toLowerCase() === "https" ? 443 : 80;
  const withPort = host === authority ? `${scheme}://${host}:${port}${rest}` : url;
  return [...new Set([url, `${scheme}://${host}${rest}`, withPort])];
}

function fields(body: Buffer): string {
  const params = new URLSearchParams(body.toString("utf8"));
  return [...new Set(params.keys())]
    .sort()
    .flatMap((name) => [...new Set(params.getAll(name))].sort().map((value) => name + value))
    .join("");
}

export const twilio: Verifier = {
  headers: ["x-twilio-signature"],
  verify: ({ body, header, secret, publicUrl }) => {
    const type = (header("content-type") ?? "").split(";", 1)[0]?.trim().toLowerCase();
    if (type !== "application/x-www-form-urlencoded") return false;
    const given = header("x-twilio-signature") ?? "";
    const signed = fields(body);
    return portVariants(publicUrl).some((url) =>
      sameSignature(createHmac("sha1", secret).update(url + signed).digest("base64"), given),
    );
  },
};
