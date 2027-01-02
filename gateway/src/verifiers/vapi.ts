// https://docs.vapi.ai/server-url/server-authentication (HMAC credential)
// https://docs.vapi.ai/server-url/end-of-call-report (signing options; read on 2027-01-02)
// Vapi's default format, which the credential must keep (README.md): the time is in milliseconds.
// The API checks the same (api/app/voice/vapi.py), and both read testdata/vapi-signature-vectors.json.
import { timestamped } from "./timestamped.ts";

export const vapi = timestamped("x-signature", "x-timestamp", (value) =>
  /^\d{13}$/.test(value) ? Number(value) / 1000 : null,
);
