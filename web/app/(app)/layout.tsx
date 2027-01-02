import Link from "next/link";
import { headers } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { PauseBanner } from "@/app/(app)/automation/banner";
import { OrganizationForm } from "@/app/(app)/organization/form";
import { signOut } from "@/app/sign-in/actions";
import { Button } from "@/components/ui/button";
import { callApi, problemMessage } from "@/lib/api";
import { signInPath } from "@/lib/next-path";
import type { Automation, Me } from "@/lib/types";

/** Everything behind sign-in. Each page still passes the token on every read of its own. */
export default async function SignedInLayout({ children }: { children: ReactNode }) {
  const me = await callApi<Me>("/me");
  if (!me.ok && me.status === 401) redirect(signInPath((await headers()).get("x-path")));
  // /me is open to every member, so its 403 means that there is no membership.
  const noOrganization = !me.ok && me.status === 403;
  const automation = me.ok ? await callApi<Automation>("/automation") : null;
  return (
    <>
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-3">
        <span className="font-semibold">AI Inbox</span>
        <nav aria-label="Main" className="flex flex-wrap gap-x-3 gap-y-1 text-sm underline">
          <Link href="/">Inbox</Link>
          <Link href="/tasks">Tasks</Link>
          <Link href="/extractions">Extractions</Link>
          <Link href="/knowledge-base">Knowledge base</Link>
          <Link href="/contacts">Contacts</Link>
          <Link href="/usage">Usage</Link>
          <Link href="/audit">Audit</Link>
          <Link href="/billing">Billing</Link>
          <Link href="/notices">Notices</Link>
        </nav>
        {me.ok && (
          <>
            <span className="text-sm">
              {me.data.org.name} · {me.data.role}
            </span>
            <span className="text-sm text-muted-foreground">
              {me.data.mail_provider === "fake" ? "Fake mail: nothing is sent" : "Real mail"}
            </span>
          </>
        )}
        <form action={signOut} className="ml-auto">
          <Button type="submit" variant="outline" size="sm">
            Sign out
          </Button>
        </form>
      </header>
      {automation && <PauseBanner initial={automation.ok ? automation.data : null} />}
      <main className="mx-auto max-w-3xl p-4">
        {me.ok ? (
          children
        ) : noOrganization ? (
          <OrganizationForm />
        ) : (
          <p role="alert">{problemMessage(me.status)}</p>
        )}
      </main>
    </>
  );
}
