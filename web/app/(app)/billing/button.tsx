"use client";

import { useActionState } from "react";
import { openCheckout, openPortal } from "@/app/(app)/billing/actions";
import { Button } from "@/components/ui/button";

const ACTIONS = {
  upgrade: { action: openCheckout, label: "Upgrade to Pro" },
  manage: { action: openPortal, label: "Manage subscription" },
};

export function BillingButton({ kind }: { kind: keyof typeof ACTIONS }) {
  const { action, label } = ACTIONS[kind];
  const [state, submit, pending] = useActionState(action, { message: "" });
  return (
    <form action={submit} className="space-y-2">
      <Button type="submit" variant={kind === "upgrade" ? "default" : "outline"} disabled={pending}>
        {pending ? "Opening Stripe…" : label}
      </Button>
      <p role="alert" className="text-sm text-destructive">
        {state.message}
      </p>
    </form>
  );
}
