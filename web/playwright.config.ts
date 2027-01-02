import { existsSync } from "node:fs";
import { defineConfig, devices } from "@playwright/test";

const WEB = "http://127.0.0.1:3100";
const API = "http://127.0.0.1:8100";
const python = existsSync("../api/.venv/bin/python") ? ".venv/bin/python" : "python";

/** Browser tests against the built app, the real API with fake mail and baseline models, and a
 * stand-in for Supabase Auth (api/tests/e2e_server.py). Needs Postgres and `npm run build`. */
export default defineConfig({
  testDir: "./e2e",
  // One database, and the tests change it.
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  use: {
    baseURL: WEB,
    trace: "retain-on-failure",
    // Stripe's pages are answered by the tests; a request that slips past them goes nowhere.
    launchOptions: { args: ["--host-resolver-rules=MAP *.stripe.com ~NOTFOUND"] },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  // Never reuse what already listens: it could be a real setup.
  webServer: [
    {
      command: `${python} -m tests.e2e_server`,
      cwd: "../api",
      url: `${API}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "npm run start -- -p 3100",
      url: `${WEB}/sign-in`,
      reuseExistingServer: false,
      // These win over web/.env.local, so the real project is never called.
      env: {
        API_URL: API,
        SUPABASE_URL: "http://127.0.0.1:54321",
        SUPABASE_PUBLISHABLE_KEY: "sb_publishable_e2e",
        MICROSOFT_SIGN_IN: "true",
        EMAIL_LINK_SIGN_IN: "true",
        APP_ORIGIN: WEB,
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
