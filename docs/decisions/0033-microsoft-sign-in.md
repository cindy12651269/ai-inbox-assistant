# ADR 0033: Sign in with Microsoft

Date: 2026-12-30 · Status: accepted (plan approved by Cindy), built against a stand-in, not run against Microsoft (task 2.18b, #34)

- **Amended by:** [ADR 0047](0047-member-notices.md) (the callback also serves sign-in by an emailed link)

## Context

Reviewers sign in with Supabase email and password, sign-ups off (ADR 0025, 0026). 2.18b adds Microsoft through Supabase's Azure provider. Microsoft can hand an app an email address the user does not own.

## Decisions

- **The flow stays on the server** (ADR 0026). A plain anchor opens `/auth/microsoft`, which starts OAuth with PKCE; `/auth/callback` exchanges the code. The verifier is an HttpOnly cookie. Supabase handles `state`. An anchor, not `Link`, which prefetches.
- **The callback address is `APP_ORIGIN`**, never the `Host` header: https, or http for localhost. `next` waits in a cookie and passes `safeNextPath` both ways.
- **Every failure looks the same** and changes no session. The code and Supabase's error text are never logged or shown; the proxy keeps the callback's query out of `x-path` and `next dev` does not log the path. A `code` elsewhere (Supabase falls back to its Site URL when the callback address is not allowed) is dropped from `x-path` and the dev log too.
- **The two routes do not read the session already there.** A Supabase client that does will load it, and may refresh it, remove it or print Supabase's error.
- **Off by default** (`MICROSOFT_SIGN_IN`): no button, and both routes are 404.
- **Two app registrations**, when there is a directory: this one (a secret, `openid email profile`) and the Outlook device-code client (public, mail permissions, ADR 0032).
- **The API does not change.** It trusts `sub` and reads org and role from `members`.

## Accepted risk: accounts are linked by verified email

Supabase links a new identity to the user with the same verified email, and has no switch to turn that off. So a Microsoft account with a user's address gets that user's org. Three defences:

1. **Personal Microsoft accounts only**, so no tenant administrator can set an arbitrary address.
2. **The `xms_edov` claim**: Supabase does not link an address Microsoft marks as unverified. **If the claim is missing, Supabase counts the address as verified**, so a live sign-in must show it, or the provider is turned off and this is reviewed again.
3. **Confirm email stays on.** With it off, Supabase links unverified addresses too.

A check in the callback would come after the link is made, so there is none. These rest on [Supabase's source](https://github.com/supabase/auth) as read on 2026-12-30; the hosted service may differ. Whether personal accounts receive `xms_edov` is not clearly documented.

## Who gets in

- Sign-ups off: an unknown Microsoft account is refused by Supabase.
- A password user with the same verified address is linked, keeps the password and keeps the org.
- A user with no org can only make a new one (ADR 0027). Nobody joins an existing org this way.
- Turning the provider off does not remove identities already linked. Removing the membership ends access (ADR 0025).
