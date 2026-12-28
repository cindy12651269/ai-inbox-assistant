"use server";

import { redirect } from "next/navigation";
import { callApi, problemMessage } from "@/lib/api";

export type BillingState = { message: string };

// Neither action reads anything the browser sent: where to go is what the API answers.
export async function openCheckout(): Promise<BillingState> {
  return open("/billing/checkout");
}

export async function openPortal(): Promise<BillingState> {
  return open("/billing/portal");
}

async function open(path: string): Promise<BillingState> {
  const result = await callApi<{ url: string }>(path, { method: "POST" });
  if (result.ok) redirect(result.data.url);
  if (result.status === 401) redirect("/sign-in?next=%2Fbilling");
  return { message: refusal(result.status, result.body) };
}

function refusal(status: number, body: unknown): string {
  // Not problemMessage(403): that is about having no organization.
  if (status === 403) return "Only an owner can change the plan.";
  if (status === 409) {
    // The API's 409 texts are written to be shown.
    const detail = (body as { detail?: unknown } | undefined)?.detail;
    if (typeof detail === "string") return `Not now: ${detail}.`;
  }
  if (status === 502) return "Stripe could not be reached. Nothing was charged; try again shortly.";
  if (status === 503) return "Billing is not available right now. Try again shortly.";
  return problemMessage(status);
}
