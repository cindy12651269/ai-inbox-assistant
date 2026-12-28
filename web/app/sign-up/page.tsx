import Link from "next/link";
import { SignUpForm } from "@/app/sign-up/form";

export default function SignUpPage() {
  return (
    <main className="mx-auto max-w-sm p-6">
      <h1 className="text-xl font-semibold">Sign up</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        AI Inbox &amp; Document Assistant. Synthetic data only.
      </p>
      <SignUpForm />
      <p className="mt-4 text-sm">
        <Link href="/sign-in" className="underline">
          Sign in to an existing account
        </Link>
      </p>
    </main>
  );
}
