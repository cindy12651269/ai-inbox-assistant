import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const at = (path: string) => fileURLToPath(new URL(path, import.meta.url));

export default defineConfig({
  resolve: {
    alias: {
      "@": at("."),
      // The real package throws outside a React Server build.
      "server-only": at("./node_modules/server-only/empty.js"),
    },
  },
  test: { include: ["tests/**/*.test.ts"] },
});
