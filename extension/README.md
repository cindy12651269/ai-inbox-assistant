# Chrome extension

A side panel with the pending reply drafts: read one, edit it, approve it ([ADR 0043](../docs/decisions/0043-chrome-extension.md)). It never sends, rejects or cancels; each draft links to its page in the web app for that. It can also make a task from a picture of the page you are on ([ADR 0044](../docs/decisions/0044-screen-capture.md)).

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

## A task from a page

1. With the panel open, press **Ctrl+Shift+Y** (**Command+Shift+Y** on a Mac). If another extension has these keys, choose others at `chrome://extensions/shortcuts` and open the panel again.
2. The panel shows the picture and who will read it. Press **Summarize** to send it, or **Discard**.
3. Check the title and the urgency, change them if needed, and press **Create task**. It is then under **Tasks** in the web app.

The API needs a vision model, the one that reads documents: `LLM_PROVIDER=ollama` with `OLLAMA_VISION_MODEL`, or `LLM_PROVIDER=openai` with a model that reads pictures.

### Privacy

- A picture is taken only when you press the keys, one at a time. There is no timer, and opening the panel takes none.
- It shows the visible part of the page, with everything on it. Look at it before you send it.
- It leaves the browser only when you press **Summarize**. It goes to your API and from there to the model that the panel names. An outside service may keep it, by its own rules.
- The extension holds it in memory only, and drops it after the answer, on discard and on sign-out. The API stores and logs nothing of it.
- Only the title and the urgency are saved. The picture and the address of the page are not.

## What it may do

| Permission | For |
|---|---|
| `sidePanel` | to show the panel |
| `storage` | to keep the sign-in in memory (`chrome.storage.session`) |
| `activeTab` | to take a picture of the tab in front after you press the keys; it ends when the tab moves to another site |
| the API's and Supabase's address | to call them; no other address can be reached |

Without the keys it cannot see any page, and it never reads your tabs or history. The password is not stored, and closing the browser signs you out.

## Check by hand

The browser test opens the panel's page in a tab, because Playwright can press neither a toolbar button nor a browser shortcut. So look at these in Chrome:

- [ ] The toolbar button opens the side panel, and it stays open when you change tabs.
- [ ] `chrome://extensions` → Details lists no access but the two addresses.
- [ ] Sign in, approve a draft, and reload its page in the web app: it is approved, and nothing was sent.
- [ ] Change the same draft in the web app first, then save your text in the panel: it says so and keeps your text.
- [ ] With the panel open, press the keys on a web page: the picture is of that page. Do it with the focus on the page, and with the focus in the panel.
- [ ] With two windows, each with its panel, press the keys: only the panel of that window shows a picture.
- [ ] Press the keys with the panel closed, then open it: there is no picture.
- [ ] Press the keys, then **Summarize** and **Create task**: the task is under **Tasks** in the web app. Use a page with made-up data.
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
