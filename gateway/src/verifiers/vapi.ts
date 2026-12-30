// https://docs.vapi.ai/server-url/server-authentication (HMAC credential)
// Vapi lets the credential choose the header names and what is signed. These are the values its
// page shows, and the credential must be set to them (README.md). The page gives no unit for the
// timestamp, so seconds and milliseconds are both read; the signed text is the header as sent.
import { timestamped } from "./timestamped.ts";

export const vapi = timestamped("x-signature", "x-timestamp", (value) => {
  if (/^\d{10}$/.test(value)) return Number(value);
  return /^\d{13}$/.test(value) ? Number(value) / 1000 : null;
});
