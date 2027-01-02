// Writes the extension to dist/, or to the folder given. The settings come from the environment (README.md).
import { cp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { build } from "esbuild";

import { ConfigError, loadConfig } from "./config.ts";
import { manifest } from "./manifest.ts";

const root = join(import.meta.dirname, "..");
const dist = process.argv[2] ?? join(root, "dist");

try {
  const config = loadConfig(process.env);
  const { version } = JSON.parse(await readFile(join(root, "package.json"), "utf8")) as { version: string };
  await rm(dist, { recursive: true, force: true });
  await mkdir(dist, { recursive: true });
  await build({
    entryPoints: [join(root, "src/panel.ts"), join(root, "src/background.ts")],
    outdir: dist,
    bundle: true,
    format: "iife",
    target: "chrome126",
    define: { CONFIG: JSON.stringify(config) },
    logLevel: "warning",
  });
  await cp(join(root, "static"), dist, { recursive: true });
  await writeFile(join(dist, "manifest.json"), `${JSON.stringify(manifest(config, version), null, 2)}\n`);
  console.log(`Built ${dist}. Load that folder in chrome://extensions with "Load unpacked".`);
} catch (error) {
  if (!(error instanceof ConfigError)) throw error;
  console.error(error.message);
  process.exitCode = 1;
}
