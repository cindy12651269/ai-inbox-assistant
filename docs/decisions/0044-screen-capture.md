# ADR 0044: A picture of the screen, taken and sent only when a person says so

Date: 2027-01-02 · Status: accepted (task 5.2, #46)

## Context

A reviewer wants a task from the page they are on. A picture of a screen can hold anything: a bank page, somebody's email, text written to fool a model. The extension had no access to any page (ADR 0043).

## Decisions

- **A keyboard shortcut takes the picture** (Ctrl+Shift+Y, or Command+Shift+Y; the person can change it). `chrome.tabs.captureVisibleTab` needs `activeTab` or `<all_urls>`. Chrome's documentation lists [what grants `activeTab`](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab#invoking-activeTab): the extension's action, a context menu item, a shortcut from the commands API, an omnibox suggestion. A button inside a side panel is not in the list. Our action opens and closes the panel. A context menu needs one more permission, `contextMenus`; a shortcut needs none.
- **The only new permission is `activeTab`.** Chrome shows no warning for it. It covers the tab in front when the keys are pressed, until that tab moves to another site. The security policy allows `data:` images, for showing the picture.
- **One place calls `captureVisibleTab`,** in the listener of the shortcut, and a test fails if there is a second. The panel must be open and signed in, and have no other picture. Only the panel of that window answers.
- **Nothing leaves the browser before "Summarize".** The panel shows the picture and who will read it: a model on the API server's own computer, or an outside service by name. The API decides that from its settings (`GET /screen-summary`): only a loopback address or Docker's name for the host counts as its own computer, and Ollama's cloud models do not.
- **The picture is in the panel's memory only.** It is dropped after the answer, on discard, on sign-out, when the sign-in ends and when another person signs in. Discard also stops a request under way.
- **`POST /screen-summary` takes the PNG as the raw body.** Token first, then at most 10 MB while reading, then the signature and at most 25 million pixels from the first bytes, and only then is it decoded. It is stored nowhere. As for documents, the model gets it in grey, at most 1600 pixels wide or high.
- **The document reader's vision model and settings** (`LLM_PROVIDER` with `OLLAMA_VISION_MODEL` or `OPENAI_MODEL`), one call, at most 90 seconds, no open transaction. Without one it says so, and nothing is called. Claude is not offered, as for documents.
- **What the picture says can only fill two fields.** A strict schema takes a title of at most 200 characters on one line and an urgency; any other answer is dropped whole. The model has no tools. The title is masked as the stored task will be.
- **The audit row** is an `llm.call` with the step `screen_summary`. Of a provider's error it holds the type and the HTTP status only.
- **The person creates the task,** through the existing `POST /tasks`, after changing what they want. If no usable answer comes, the task may exist, so the panel does not ask again and links to the list.
- **The web app shows the open tasks** at `/tasks`, read only. It had no such page, and the task would have been invisible.

## Limits

- `activeTab` lasts while the tab stays on the site, so Chrome would allow a second picture without the keys. Our code does not take one.
- "Own computer" is what the address says. A proxy on that computer could still pass the picture on.
- An outside service may keep what it gets, by its own rules.
- The model can be fooled into a wrong title or urgency. That is why a person checks both.
- There is no rate limit for a signed-in user (#137).
- Playwright cannot press a browser shortcut. The browser test uses stand-ins for the event and for `captureVisibleTab`; the real ones are checked by hand (`extension/README.md`).
- Not in the public demo.
