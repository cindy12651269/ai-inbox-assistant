import type { Config } from "./config.ts";

/** Everything the extension may do. test/manifest.test.ts fails if this grows. */
export function manifest(config: Config, version: string) {
  const hosts = [...new Set([config.apiUrl, config.supabaseUrl])];
  return {
    manifest_version: 3,
    name: "AI Inbox Assistant",
    version,
    description: "Read, edit and approve reply drafts in the side panel. It never sends.",
    minimum_chrome_version: "126",
    action: { default_title: "Open the drafts" },
    side_panel: { default_path: "panel.html" },
    background: { service_worker: "background.js" },
    permissions: ["sidePanel", "storage"],
    host_permissions: hosts.map((host) => `${host}/*`),
    content_security_policy: {
      extension_pages: [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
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
