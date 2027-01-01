# ADR 0043: A Chrome side panel that approves and edits, and can do little else

Date: 2027-01-01 · Status: accepted (task 5.1, #45)

## Context

A reviewer wants to clear pending drafts beside whatever page they are on. An extension runs in the browser where the person is signed in everywhere, shows text that strangers wrote, and holds a token that can approve.

## Decisions

- **Few permissions:** `sidePanel`, `storage`, and the addresses of the API and of Supabase. No content script, tabs, history or `<all_urls>`; a test compares the whole manifest. Plain TypeScript and DOM, no runtime dependency, one bundled file.
- **Settings are fixed by the build** and checked as in `mcp/`: https, or http for this computer only, and only a key known to be public (`sb_publishable_…`, or the older `anon` one).
- **Called from the browser, without CORS.** ADR 0026 keeps the web app's browser code away from the API. The extension is a second client with its own token, and Chrome lets it through by its host permission. The API got no CORS rule, so other websites still cannot read it.
- **Sign-in:** email and password, straight to Supabase. The tokens are in `chrome.storage.session`, for extension pages only: in memory, and gone with the browser. Every window has its own panel, so renewals take turns through the browser's lock (`navigator.locks`): a refresh token that is used twice would end the session. Signing out clears first, clears again after any renewal under way, then tells Supabase; it reaches every window at once.
- **A session that ends is not a sign-out.** The typed text stays in the panel's memory for the same person; another person gets an empty panel.
- **Approve and edit are the web app's endpoints**, with the version that was shown. An edited text can only be saved, not approved as it was. After a conflict the draft is read again, the typed text stays beside it, and the ticks go, since they were for another text. Nothing is repeated by itself. No answer is reported as "may or may not have been saved".
- **Text from outside is text.** Everything reaches the page through one function that makes text nodes and shows hidden characters, by the rule of `mcp/src/text.ts` (a test compares them for every character). The security policy also forbids HTML from strings (Trusted Types), other scripts and other addresses. A text box must hold the real characters, so a reply that has hidden ones is shown a second time, marked.
- **`via: "extension"`** is the second word allowed in the audit row, on approve and now also on edit. It is the client's own statement, and nothing is decided by it.

## Limits

- It works against an API that someone runs: the public demo has no sign-in. It is loaded unpacked and not published.
- `http://localhost` is for development. Any other address must be https.
- The browser test opens the panel's page in a tab; the toolbar button and the real side panel are checked by hand (`extension/README.md`).
- Another program of the same user can read the browser's memory. We do not defend against that.
- There is no "remember this" note, sending, rejecting or cancelling in the panel. Screen capture is #46, and will need its own permission decision.
