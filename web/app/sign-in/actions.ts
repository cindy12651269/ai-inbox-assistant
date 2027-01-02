"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { requestLink } from "@/lib/email-link";
import { safeNextPath } from "@/lib/next-path";
import { isSessionCookie, requestClient } from "@/lib/supabase";

/** `message` is a problem, `sent` what was done. */
export type SignInState = { email: string; message: string; sent?: string };

export async function signIn(_previous: SignInState, form: FormData): Promise<SignInState> {
  const email = String(form.get("email") ?? "").trim();
  if (form.get("how") === "link") return requestLink(email, form.get("next"));
  const password = String(form.get("password") ?? "");
  if (!email || !password) return { email, message: "Enter your email and password." };

  const supabase = await requestClient();
  const { error } = await supabase.auth.signInWithPassword({ email, password });
  if (error) {
    // Supabase's own text is not shown: one message, whether or not the account exists.
    const refused = error.status && error.status < 500 && error.status !== 429;
    return {
      email,
      message: refused
        ? "The email or password is not right."
        : "Sign-in is not available right now. Try again shortly.",
    };
  }
  redirect(safeNextPath(form.get("next")));
}

/** Ends this session only; other devices stay signed in. */
export async function signOut(): Promise<void> {
  const supabase = await requestClient();
  await supabase.auth.signOut({ scope: "local" });
  // Whatever Supabase answered, this browser is signed out.
  const store = await cookies();
  for (const { name } of store.getAll()) if (isSessionCookie(name)) store.delete(name);
  redirect("/sign-in");
}
