// Our own scheme for web forms (ADR 0031); the sender signs as `timestamped` describes.
import { timestamped } from "./timestamped.ts";

export const form = timestamped("x-form-signature", "x-form-timestamp", (value) =>
  /^\d{10}$/.test(value) ? Number(value) : null,
);
