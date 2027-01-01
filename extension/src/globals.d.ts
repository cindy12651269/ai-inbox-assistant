// What the extension uses of Chrome's API, and nothing else.
interface StorageChange {
  oldValue?: unknown;
  newValue?: unknown;
}

declare const chrome: {
  sidePanel: { setPanelBehavior(behavior: { openPanelOnActionClick: boolean }): Promise<void> };
  storage: {
    session: {
      get(key: string): Promise<Record<string, unknown>>;
      set(items: Record<string, unknown>): Promise<void>;
      remove(key: string): Promise<void>;
      setAccessLevel(access: { accessLevel: "TRUSTED_CONTEXTS" }): Promise<void>;
      onChanged: { addListener(listener: (changes: Record<string, StorageChange>) => void): void };
    };
  };
};

/** Put in by scripts/build.ts. */
declare const CONFIG: import("../scripts/config.ts").Config;
