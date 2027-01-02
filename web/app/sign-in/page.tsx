import Link from "next/link";
import { SignInForm } from "@/app/sign-in/form";
import { emailLinkOn, microsoftSignInOn } from "@/lib/config";
import { safeNextPath } from "@/lib/next-path";

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string | string[]; error?: string | string[] }>;
}) {
  const { next, error } = await searchParams;
  return (
    <main className="mx-auto max-w-sm p-6">
      <h1 className="text-xl font-semibold">Sign in</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        AI Inbox &amp; Document Assistant. Synthetic data only.
      </p>
      {error === "microsoft" && (
        <p role="alert" className="mt-4 text-sm text-destructive">
          Microsoft sign-in did not work. It works only for an account that already has access.
        </p>
      )}
      {error === "link" && (
        <p role="alert" className="mt-4 text-sm text-destructive">
          That sign-in did not work. A link works once, for an hour, and only in the browser that
          asked for it. Ask for a new one, or use your password.
        </p>
      )}
      <SignInForm next={safeNextPath(next)} link={emailLinkOn()} />
      {microsoftSignInOn() && (
        <p className="mt-4 text-sm">
          {/* A plain anchor: the Link component prefetches, which would start a sign-in. */}
          <a
            href={`/auth/microsoft?next=${encodeURIComponent(safeNextPath(next))}`}
            className="underline"
          >
            Sign in with Microsoft
          </a>
        </p>
      )}
      <p className="mt-4 text-sm">
        <Link href="/sign-up" className="underline">
          Create an account
        </Link>
      </p>
    </main>
  );
}
