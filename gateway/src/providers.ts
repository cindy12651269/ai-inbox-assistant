// The one table of providers. A new one is a verifier and a row here (see README.md).
import { form } from "./verifiers/form.ts";
import { quickbooks } from "./verifiers/quickbooks.ts";
import { stripe } from "./verifiers/stripe.ts";
import { twilio } from "./verifiers/twilio.ts";
import type { Verifier } from "./verifiers/types.ts";
import { vapi } from "./verifiers/vapi.ts";

export interface Provider {
  name: string;
  route: string;
  verifier: Verifier;
  /** The provider is on when its secret, and every other setting named here, is set. */
  secretSetting: string;
  /** For a scheme that signs the public URL: the setting that gives it. */
  publicUrlSetting?: string;
  /** A fixed path of the API, or the name of the setting that gives it. */
  upstream: { path: string } | { setting: string };
}

export const PROVIDERS: readonly Provider[] = [
  {
    name: "stripe",
    route: "/webhooks/stripe",
    verifier: stripe,
    secretSetting: "STRIPE_WEBHOOK_SECRET",
    upstream: { path: "/billing/webhook" },
  },
  // The API has no endpoint for these yet: each is off until its own issue adds one.
  {
    name: "form",
    route: "/webhooks/form",
    verifier: form,
    secretSetting: "GATEWAY_FORM_SECRET",
    upstream: { setting: "GATEWAY_FORM_UPSTREAM_PATH" },
  },
  {
    name: "twilio",
    route: "/webhooks/twilio",
    verifier: twilio,
    secretSetting: "GATEWAY_TWILIO_AUTH_TOKEN",
    publicUrlSetting: "GATEWAY_TWILIO_PUBLIC_URL",
    upstream: { setting: "GATEWAY_TWILIO_UPSTREAM_PATH" },
  },
  {
    name: "vapi",
    route: "/webhooks/vapi",
    verifier: vapi,
    secretSetting: "GATEWAY_VAPI_SECRET",
    upstream: { setting: "GATEWAY_VAPI_UPSTREAM_PATH" },
  },
  {
    name: "quickbooks",
    route: "/webhooks/quickbooks",
    verifier: quickbooks,
    secretSetting: "GATEWAY_QUICKBOOKS_VERIFIER_TOKEN",
    upstream: { setting: "GATEWAY_QUICKBOOKS_UPSTREAM_PATH" },
  },
];
