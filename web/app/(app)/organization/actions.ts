"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { callApi, problemMessage } from "@/lib/api";

export type OrganizationState = { name: string; message: string };

export async function createOrganization(
  _previous: OrganizationState,
  form: FormData,
): Promise<OrganizationState> {
  const name = String(form.get("name") ?? "").trim();
  if (!name) return { name, message: "Enter a name for the organization." };

  const result = await callApi("/orgs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!result.ok) {
    if (result.status === 401) redirect("/sign-in");
    // 409: they have one already (another tab, or a second press), so show it.
    if (result.status !== 409) {
      const detail = (result.body as { detail?: unknown } | undefined)?.detail;
      const message =
        result.status === 422 && typeof detail === "string"
          ? `Refused: ${detail}.`
          : problemMessage(result.status);
      return { name, message };
    }
  }
  revalidatePath("/", "layout");
  redirect("/");
}
