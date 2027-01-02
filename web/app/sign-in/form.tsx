"use client";

import { useActionState } from "react";
import { signIn, type SignInState } from "@/app/sign-in/actions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function SignInForm({ next, link }: { next: string; link: boolean }) {
  const [state, action, pending] = useActionState<SignInState, FormData>(signIn, {
    email: "",
    message: "",
  });
  return (
    <form action={action} className="mt-6 space-y-4">
      <input type="hidden" name="next" value={next} />
      <div className="space-y-2">
        <Label htmlFor="email">Email</Label>
        <Input
          id="email"
          name="email"
          type="email"
          autoComplete="username"
          defaultValue={state.email}
          required
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor="password">Password</Label>
        <Input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
        />
      </div>
      <p role="alert" className="text-sm text-destructive">
        {state.message}
      </p>
      <p role="status" className="text-sm">
        {state.sent}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={pending}>
          {pending ? "One moment…" : "Sign in"}
        </Button>
        {link && (
          // The password is not needed for it; the address is checked on the server.
          <Button
            type="submit"
            name="how"
            value="link"
            variant="outline"
            formNoValidate
            disabled={pending}
          >
            Email me a link
          </Button>
        )}
      </div>
    </form>
  );
}
