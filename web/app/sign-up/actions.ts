"use server";

import { redirect } from "next/navigation";
import { requestClient } from "@/lib/supabase";

export type SignUpState = { email: string; message: string };

const MIN_PASSWORD = 8;
// Said for every refusal, so that none of them tells whether the address has an account.
const REFUSED =
  "The account could not be created. Check the email address and choose a password that is " +
  "hard to guess. If you already have an account, sign in.";
const OFF = "Sign-up is turned off at the moment.";
const UNAVAILABLE = "Sign-up is not available right now. Try again shortly.";
// Also what an address that has an account gets when Supabase confirms addresses.
const NOT_SIGNED_IN =
  "You are not signed in yet. If a confirmation email arrives, follow its link and then sign " +
  "in. If you already have an account, sign in.";

/** Neither the email nor the password is logged, and Supabase's own text is never shown. */
export async function signUp(_previous: SignUpState, form: FormData): Promise<SignUpState> {
  const email = String(form.get("email") ?? "").trim();
  const password = String(form.get("password") ?? "");
  if (!email || !password) return { email, message: "Enter your email and a password." };
  if (password.length < MIN_PASSWORD) {
    return { email, message: `Use a password of at least ${MIN_PASSWORD} characters.` };
  }

  const supabase = await requestClient();
  const { data, error } = await supabase.auth.signUp({ email, password });
  if (error) {
    if (error.code === "signup_disabled" || error.code === "email_provider_disabled") {
      return { email, message: OFF };
    }
    const refused = error.status && error.status < 500 && error.status !== 429;
    return { email, message: refused ? REFUSED : UNAVAILABLE };
  }
  if (!data.session) return { email, message: NOT_SIGNED_IN };
  redirect("/");
}
