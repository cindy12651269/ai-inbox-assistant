# MCP server

Lets an MCP client such as Claude Desktop search the inbox, read a draft, search the knowledge base and, with a person's yes, approve a draft ([ADR 0041](../docs/decisions/0041-mcp-server.md)). It runs on your machine and only calls the FastAPI backend, as you.

| Tool | Does |
|---|---|
| `search_inbox` | Lists messages by sender or subject, with the state of their draft |
| `get_draft` | One draft, the email it answers, its cited passages, its version and SHA-256 |
| `approve_draft` | Asks you in a dialog, showing the recipient and the full text. **Approving never sends.** |
| `query_knowledge_base` | Passages that match a question, with their source |

There is no tool that sends, edits, rejects or cancels: that is done in the web app.

**The public demo has no account sign-in, so these tools do not work against it.** They work against an API on your machine, with your Supabase test user.

## Set up

Needs Node 24, and the local API and web app from [web/README.md](../web/README.md#run-it) running (`local_web` on port 8000, the web app on port 3000).

```sh
cd mcp && npm ci && npm run build
export API_URL=http://127.0.0.1:8000 WEB_URL=http://localhost:3000
export SUPABASE_URL=https://<project-ref>.supabase.co SUPABASE_PUBLISHABLE_KEY=sb_publishable_…
npm run login        # asks for the email and a hidden password, once
```

Only the refresh token is kept, in `~/.config/ai-inbox-mcp/`, in a file that only you can read. To sign this computer out, delete that file.

| Setting | Meaning |
|---|---|
| `API_URL` | The API. https, or http on this machine |
| `WEB_URL` | The web app, for the address of a draft |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | As in `web/.env.local`. The publishable key is public by design; a secret key is refused |

**Never put a password or a token in the client's configuration.** There is no setting for one.

### Claude Desktop

Settings → Developer → Edit Config, then restart the app. Use full paths: `which node` and `pwd` print them.

```json
{
  "mcpServers": {
    "ai-inbox": {
      "command": "/full/path/to/node",
      "args": ["/full/path/to/mcp/dist/main.js"],
      "env": {
        "API_URL": "http://127.0.0.1:8000",
        "WEB_URL": "http://localhost:3000",
        "SUPABASE_URL": "https://<project-ref>.supabase.co",
        "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_…"
      }
    }
  }
}
```

`approve_draft` needs a client that can show a dialog (MCP form elicitation). We found no statement that Claude Desktop can (2027-01-01). Without it the tool refuses and gives the draft's web address; the other three tools do not need it. Claude Code documents the dialog:

```sh
claude mcp add ai-inbox --env API_URL=$API_URL --env WEB_URL=$WEB_URL \
  --env SUPABASE_URL=$SUPABASE_URL --env SUPABASE_PUBLISHABLE_KEY=$SUPABASE_PUBLISHABLE_KEY \
  -- "$(which node)" "$PWD/dist/main.js"
```

## Hand test

Not done yet. With the API, the web app and the sign-in above:

1. Claude Desktop lists four tools for `ai-inbox`.
2. "Search my inbox for invoice": messages come back, and none from another organization.
3. "Show me the draft for the first one": the text is the one on the draft's web page.
4. "What does the knowledge base say about opening hours?": passages with their source.
5. "Approve that draft" (pick one without warnings). With a dialog: check the recipient and the text, and decline. The web page still says pending. Ask again and accept: it says approved and **not** sent. Without a dialog: a refusal with the web address, and the draft is still pending.
6. In the web app's audit log, `draft.approve` shows `via: mcp` and your user.
7. Ask to approve a draft with warnings: refused, with the web address.
8. Delete the file in `~/.config/ai-inbox-mcp/`, restart the client and search: it says to run `login` again.

## Checks

```sh
npm run lint && npm run typecheck && npm test && npm run build
cd ../api && .venv/bin/pytest -q tests/test_mcp_e2e.py   # the built server against the real API
```
