"use client";

import { useActionState } from "react";
import { createOrganization } from "@/app/(app)/organization/actions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function OrganizationForm() {
  const [state, action, pending] = useActionState(createOrganization, { name: "", message: "" });
  return (
    <>
      <h1 className="text-xl font-semibold">Create your organization</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        You do not belong to an organization yet. You will be its owner. To join an existing one
        instead, ask its owner to add you. Use a made-up name: synthetic data only.
      </p>
      <form action={action} className="mt-6 max-w-sm space-y-4">
        <div className="space-y-2">
          <Label htmlFor="name">Organization name</Label>
          <Input id="name" name="name" defaultValue={state.name} maxLength={200} required />
        </div>
        <p role="alert" className="text-sm text-destructive">
          {state.message}
        </p>
        <Button type="submit" disabled={pending}>
          {pending ? "Creating…" : "Create organization"}
        </Button>
      </form>
    </>
  );
}
