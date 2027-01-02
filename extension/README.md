# Chrome extension

A side panel with the pending reply drafts: read one, edit it, approve it ([ADR 0043](../docs/decisions/0043-chrome-extension.md)). It never sends, rejects or cancels; each draft links to its page in the web app for that.

![Approving a draft in the side panel; the web app on the left then shows it as approved](docs/approve.gif)

*Recorded from the browser test, with synthetic data. The panel's page is shown beside the web app.*

**It works against an API that you run yourself.** The public demo has no sign-in, so the extension cannot be used with it, and it is not in the Chrome Web Store.

## Build and load

Needs Node 24, Chrome 126 or later, the API and the web app running with Supabase sign-in, and an account in an organization.

```bash
cd extension
npm ci
API_URL=http://localhost:8000 \
WEB_URL=http://localhost:3000 \
SUPABASE_URL=https://<project>.supabase.co \
SUPABASE_PUBLISHABLE_KEY=sb_publishable_... \
npm run build
```

1. Open `chrome://extensions` and switch on **Developer mode**.
2. Press **Load unpacked** and choose `extension/dist`.
3. Press the extension's button in the toolbar (pin it from the puzzle menu). The side panel opens.

The four settings are built in, and none is a secret. The build stops for a secret key, and for an `http` address that is not this computer. After a change, build again and press the reload arrow in `chrome://extensions`. No `.env` file is read.

## What it may do

| Permission | For |
|---|---|
| `sidePanel` | to show the panel |
| `storage` | to keep the sign-in in memory (`chrome.storage.session`) |
| the API's and Supabase's address | to call them; no other address can be reached |

It cannot see your tabs, history or any page. The password is not stored, and closing the browser signs you out.

## Check by hand

The browser test opens the panel's page in a tab, because Playwright cannot press a toolbar button. So look at these in Chrome:

- [ ] The toolbar button opens the side panel, and it stays open when you change tabs.
- [ ] `chrome://extensions` → Details lists no access but the two addresses.
- [ ] Sign in, approve a draft, and reload its page in the web app: it is approved, and nothing was sent.
- [ ] Change the same draft in the web app first, then save your text in the panel: it says so and keeps your text.
- [ ] Make the panel as narrow as Chrome allows, and use it with the keyboard only.
- [ ] Close Chrome completely and open it again: the panel asks you to sign in. (With "Continue where you left off" too.)

## Tests

```bash
npm run lint && npm run typecheck && npm test   # a fake backend, no browser
npm run e2e                                     # the built extension in Chromium
```

`npm run e2e` needs Postgres and the built web app, as `web/` does (`npx playwright install chromium` once). To record the GIF again:

```bash
GIF_FRAMES=/tmp/frames npm run e2e
ffmpeg -y -framerate 1 -i /tmp/frames/web-%03d.png -framerate 1 -i /tmp/frames/panel-%03d.png -filter_complex \
  "[1]pad=iw+2:ih:2:0:color=gray[p];[0][p]hstack,split[a][b];[a]palettegen=max_colors=64[c];[b][c]paletteuse=dither=none" \
  docs/approve.gif
```
