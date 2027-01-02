// Takes a picture of the page beside the panel, when the person presses the keyboard shortcut and at
// no other time. The shortcut also is what gives the extension access to that one tab (`activeTab`);
// a button in the panel would not (ADR 0044).

const COMMAND = "capture";
/** The API's own limit (api/app/domain/screen.py). */
export const MAX_PICTURE_BYTES = 10_000_000;

const PNG = "data:image/png;base64,";

/** `press` gets a function that takes the picture, and decides whether to call it. Every window has
 * its own panel, and only the one of the window where the shortcut was pressed answers. */
export function onShortcut(window: number, press: (take: () => Promise<string>) => void): void {
  chrome.commands.onCommand.addListener((command, tab) => {
    if (command !== COMMAND || tab?.windowId !== window) return;
    press(() => chrome.tabs.captureVisibleTab(window, { format: "png" }));
  });
}

export const thisWindow = async (): Promise<number> => (await chrome.windows.getCurrent()).id ?? -1;

/** The keys as Chrome shows them, or "" if none are set: another extension may have them. */
export async function shortcut(): Promise<string> {
  return (await chrome.commands.getAll()).find(({ name }) => name === COMMAND)?.shortcut ?? "";
}

/** The picture as it is sent, or null if it is no PNG or too large. */
export function pictureFile(url: string): Blob | null {
  if (!url.startsWith(PNG) || (url.length - PNG.length) * 0.75 > MAX_PICTURE_BYTES + 2) return null;
  const bytes = Uint8Array.from(atob(url.slice(PNG.length)), (c) => c.charCodeAt(0));
  return bytes.length > MAX_PICTURE_BYTES ? null : new Blob([bytes], { type: "image/png" });
}
