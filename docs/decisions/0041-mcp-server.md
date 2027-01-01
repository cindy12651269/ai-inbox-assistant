# ADR 0041: An MCP server that reads, and approves only with a person's yes

Date: 2027-01-01 · Status: accepted (task 2.17, #32)

## Context

An MCP client lets a model work the inbox. The model reads emails that strangers wrote, so it may be talked into calling a tool. Nothing is sent without a recorded human approval, so an approval through MCP must still be a person's.

## Decisions

- **Four tools, and no others:** `search_inbox`, `get_draft`, `approve_draft`, `query_knowledge_base`. `mcp/` is strict TypeScript on the official SDK (`@modelcontextprotocol/server` 2.x), over stdio. It only calls the FastAPI backend, as the signed-in person, so RLS and the review rules apply unchanged.
- **The approval is asked outside the model.** `approve_draft` takes the draft id, the version and the SHA-256 of the text. It reads the draft again, refuses if either differs, and asks with MCP form elicitation, showing the recipient and the whole text. After the answer it reads and compares once more, and the API checks the version in the same statement as the change.
  - An answer counts only together with a note the server signed when it asked about exactly this draft (10 minutes, key in memory). One handler serves the older protocol and 2026-07-28.
  - No dialog in the client: refused, with the web address. Tool annotations and the model's word decide nothing.
  - A draft with guardrail flags is refused: its warnings are read and acknowledged on the web page.
- **Same endpoint as the web app.** The request adds `via: "mcp"`, the only word accepted. It is written in the audit row and shown in the audit log. It is the client's own statement, so nothing is decided by it.
- **Text from outside is data.** It comes back as JSON inside `<untrusted-data>`, with `<` escaped, lengths limited and hidden characters made visible; the server's instructions say that it is never an instruction. This helps the model, and is not what protects the approval.
- **Sign-in.** `login` asks for the email and a hidden password in a terminal and keeps only the refresh token (mode 0600, one file for each Supabase project, outside the repository). Access tokens stay in memory. Supabase replaces the refresh token at each use, so processes take turns through a lock file and replace the token in one step. An ended session says to run `login` again.
- **Logs** (stderr) hold the tool's name, the outcome and the duration. Errors are fixed sentences.

## Additions to the API

Read only, for owner and reviewer alike, and not in the public demo.

- `GET /messages?q=`: sender or subject contains the text (at most 100 characters). uvicorn's access log no longer holds the query of any address, since a search may be an email address.
- `POST /kb/query`: the drafts' own search, at most 5 passages and a question of at most 500 characters. Its model call is audited as in triage. It is a POST so that the question is in no address.

## Limits

- A client that answers its dialogs by itself (a hook, or a dishonest client) can say yes without a person. It runs as the user, who could approve in the web app too; the audit row names them.
- We found no statement that Claude Desktop shows form dialogs. Where it does not, approvals stay in the web app.
- The public demo has no sign-in, so the tools work against a local API only.
- There is no rate limit for a signed-in user (#137).
- On Windows the token file is protected by the user's folder, not by its mode.
