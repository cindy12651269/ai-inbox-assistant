import type { Config } from "./config.ts";

/** Everything the extension may do. test/manifest.test.ts fails if this grows. */
export function manifest(config: Config, version: string) {
  const hosts = [...new Set([config.apiUrl, config.supabaseUrl])];
  return {
    manifest_version: 3,
    name: "AI Inbox Assistant",
    version,
    description: "Approve reply drafts in the side panel, and make a task from a picture that you take. It never sends email.",
    minimum_chrome_version: "126",
    action: { default_title: "Open the drafts" },
    side_panel: { default_path: "panel.html" },
    background: { service_worker: "background.js" },
    // Pressing these keys gives access to the tab in front, until it moves to another site.
    commands: {
      capture: {
        suggested_key: { default: "Ctrl+Shift+Y", mac: "Command+Shift+Y" },
        description: "Take a picture of this page, to make a task from it",
      },
    },
    permissions: ["sidePanel", "storage", "activeTab"],
    host_permissions: hosts.map((host) => `${host}/*`),
    content_security_policy: {
      extension_pages: [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src data:", // the picture, which is never written to a file
        `connect-src ${hosts.join(" ")}`,
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
        // No text can become markup, even by mistake.
        "require-trusted-types-for 'script'",
        "trusted-types 'none'",
      ].join("; "),
    },
  };
}
