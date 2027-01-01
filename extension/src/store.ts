import { KEY, type Saved, type Store } from "./session.ts";

const area = chrome.storage.session;

export const browserStore: Store = {
  read: async () => ((await area.get(KEY))[KEY] as Saved | undefined) ?? null,
  write: (saved) => area.set({ [KEY]: saved }),
  clear: () => area.remove(KEY),
  // The lock is shared by the panels of all windows, and freed if one of them closes.
  locked: async <T>(work: () => Promise<T>) => (await navigator.locks.request("session", work)) as T,
};

/** Already Chrome's default; said here so that it cannot change unseen. */
export const keepToTrustedPages = () => area.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

/** Another window signed in or out. */
export function onSessionChange(listener: (now: Saved | null) => void): void {
  area.onChanged.addListener((changes) => {
    const change = changes[KEY];
    if (change) listener((change.newValue as Saved | undefined) ?? null);
  });
}
