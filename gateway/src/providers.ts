// The one table of providers. A new one is a verifier and a row here (see README.md).
import { stripe } from "./verifiers/stripe.ts";
import type { Verifier } from "./verifiers/types.ts";

export interface Provider {
  name: string;
  route: string;
  verifier: Verifier;
  /** The provider is on when its secret, and every other setting named here, is set. */
  secretSetting: string;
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
];
