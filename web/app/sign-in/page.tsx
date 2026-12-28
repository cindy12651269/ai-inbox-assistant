import Link from "next/link";
import { SignInForm } from "@/app/sign-in/form";
import { safeNextPath } from "@/lib/next-path";

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string | string[] }>;
}) {
  const { next } = await searchParams;
  return (
    <main className="mx-auto max-w-sm p-6">
      <h1 className="text-xl font-semibold">Sign in</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        AI Inbox &amp; Document Assistant. Synthetic data only.
      </p>
      <SignInForm next={safeNextPath(next)} />
      <p className="mt-4 text-sm">
        <Link href="/sign-up" className="underline">
          Create an account
        </Link>
      </p>
    </main>
  );
}
