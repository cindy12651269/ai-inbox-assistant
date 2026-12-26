import Link from "next/link";
import type { ReactNode } from "react";
import { signOut } from "@/app/sign-in/actions";
import { Button } from "@/components/ui/button";
import { read } from "@/lib/api";
import type { Me } from "@/lib/types";

/** Everything behind sign-in. Each page still passes the token on every read of its own. */
export default async function SignedInLayout({ children }: { children: ReactNode }) {
  const me = await read<Me>("/me");
  return (
    <>
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-3">
        <span className="font-semibold">AI Inbox</span>
        <nav aria-label="Main" className="flex flex-wrap gap-x-3 gap-y-1 text-sm underline">
          <Link href="/">Inbox</Link>
          <Link href="/extractions">Extractions</Link>
          <Link href="/knowledge-base">Knowledge base</Link>
          <Link href="/audit">Audit</Link>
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
      <main className="mx-auto max-w-3xl p-4">
        {me.ok ? children : <p role="alert">{me.message}</p>}
      </main>
    </>
  );
}
