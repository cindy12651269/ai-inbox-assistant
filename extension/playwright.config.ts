import { existsSync } from "node:fs";
import { defineConfig } from "@playwright/test";

import { API, env, WEB } from "./e2e/helpers.ts";

const python = existsSync("../api/.venv/bin/python") ? ".venv/bin/python" : "python";

/** The built extension in Chromium, against the real API and web app with a stand-in for Supabase
 * Auth, as in web/playwright.config.ts. Needs Postgres and `npm run build` in web/. */
export default defineConfig({
  testDir: "./e2e",
  // One database, and the tests change it.
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env["CI"],
  // Never reuse what already listens: it could be a real setup.
  webServer: [
    { command: `${python} -m tests.e2e_server`, cwd: "../api", url: `${API}/health`, reuseExistingServer: false, timeout: 120_000 },
    {
      command: "npm run start -- -p 3100",
      cwd: "../web",
      url: `${WEB}/sign-in`,
      reuseExistingServer: false,
      // These win over web/.env.local, so the real project is never called.
      env: { ...env, APP_ORIGIN: WEB, NEXT_TELEMETRY_DISABLED: "1" },
    },
  ],
});
