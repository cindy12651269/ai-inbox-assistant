import Link from "next/link";
import { BillingButton } from "@/app/(app)/billing/button";
import { read } from "@/lib/api";
import { formatCount, formatMonth, words } from "@/lib/format";
import type { Billing, Me } from "@/lib/types";

/** The org's plan and this month's use. Only an owner is offered Stripe; the API decides. */
export default async function BillingPage({
  searchParams,
}: {
  searchParams: Promise<{ checkout?: string | string[] }>;
}) {
  const { checkout } = await searchParams;
  const [me, plan] = await Promise.all([read<Me>("/me"), read<Billing>("/billing")]);
  if (!plan.ok) {
    return (
      <>
        <h1 className="text-xl font-semibold">Billing</h1>
        <p role="alert" className="mt-4">
          {plan.message}
        </p>
      </>
    );
  }
  const { data } = plan;
  const owner = me.ok && me.data.role === "owner";
  // Coming back from Checkout grants nothing: only Stripe's webhook changes the plan.
  const confirming = checkout === "success" && data.plan !== "pro";
  return (
    <>
      <h1 className="text-xl font-semibold">Billing</h1>
      <p className="text-sm text-muted-foreground">Stripe test mode: no real money.</p>
      {confirming && (
        <p role="status" className="mt-4 rounded-md border p-3">
          Your payment is being confirmed. <Link href="/billing?checkout=success">Reload</Link> this
          page in a moment.
        </p>
      )}
      <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
        <dt className="font-medium">Plan</dt>
        <dd>{data.plan === "pro" ? "Pro" : "Free"}</dd>
        {data.status && (
          <>
            <dt className="font-medium">Subscription</dt>
            <dd>{words(data.status)}</dd>
          </>
        )}
        <dt className="font-medium">Messages</dt>
        <dd>
          {formatCount(data.used)} of {formatCount(data.cap)} used
        </dd>
        <dt className="font-medium">Month</dt>
        <dd>{formatMonth(data.period)} (UTC)</dd>
      </dl>
      <div className="mt-6 space-y-3">
        {!data.configured ? (
          <p>Billing is not set up on this server, so the plan cannot be changed here.</p>
        ) : !owner ? (
          <p>Only an owner can change the plan.</p>
        ) : (
          <>
            {data.can_upgrade && <BillingButton kind="upgrade" />}
            {data.can_manage && <BillingButton kind="manage" />}
          </>
        )}
      </div>
    </>
  );
}
