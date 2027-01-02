import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";

import { ConfigError, loadConfig } from "../scripts/config.ts";
import { manifest } from "../scripts/manifest.ts";

const env = {
  API_URL: "http://127.0.0.1:8000",
  WEB_URL: "https://web.example.com",
  SUPABASE_URL: "https://project.example.com/",
  SUPABASE_PUBLISHABLE_KEY: "sb_publishable_abc",
};
const jwt = (role: string) => `e30.${Buffer.from(JSON.stringify({ role })).toString("base64url")}.x`;

test("the manifest asks for nothing more", () => {
  const made: Record<string, unknown> = manifest(loadConfig(env), "1.2.3");
  assert.deepEqual(made["permissions"], ["sidePanel", "storage", "activeTab"]);
  assert.deepEqual(made["host_permissions"], ["http://127.0.0.1:8000/*", "https://project.example.com/*"]);
  // Any other key (content_scripts, optional_permissions, externally_connectable...) is a new power.
  assert.deepEqual(Object.keys(made).sort(), [
    "action",
    "background",
    "commands",
    "content_security_policy",
    "description",
    "host_permissions",
    "manifest_version",
    "minimum_chrome_version",
    "name",
    "permissions",
    "side_panel",
    "version",
  ]);
  assert.equal(
    (made["content_security_policy"] as { extension_pages: string }).extension_pages,
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; " +
      "connect-src http://127.0.0.1:8000 https://project.example.com; object-src 'none'; base-uri 'none'; " +
      "form-action 'none'; frame-ancestors 'none'; require-trusted-types-for 'script'; trusted-types 'none'",
  );
});

test("one shortcut, for the picture, and a description that Chrome accepts", () => {
  const { commands, description } = manifest(loadConfig(env), "1.2.3");
  assert.deepEqual(Object.keys(commands), ["capture"]); // `_execute_action` would only open the panel
  assert.ok(description.length <= 132);
});

test("unsafe settings stop the build, without showing the value", () => {
  const bad: [keyof typeof env, string][] = [
    ["API_URL", "http://api.example.com"],
    ["API_URL", "https://*/"],
    ["API_URL", "https://*.example.com"],
    ["API_URL", "https://a:b@example.com"],
    ["SUPABASE_URL", "https://example.com/path"],
    ["SUPABASE_URL", "https://example.com; script-src *"],
    ["WEB_URL", "javascript:alert(1)"],
    ["WEB_URL", ""],
    ["SUPABASE_PUBLISHABLE_KEY", "sb_secret_abc"],
    ["SUPABASE_PUBLISHABLE_KEY", jwt("service_role")],
    ["SUPABASE_PUBLISHABLE_KEY", "something-else"],
    ["SUPABASE_PUBLISHABLE_KEY", ""],
  ];
  for (const [name, value] of bad) {
    assert.throws(
      () => loadConfig({ ...env, [name]: value }),
      (error) => error instanceof ConfigError && error.message.includes(name) && (!value || !error.message.includes(value)),
      `${name}=${value}`,
    );
  }
  loadConfig({ ...env, SUPABASE_PUBLISHABLE_KEY: jwt("anon") });
});

test("a build without settings fails", async () => {
  const code = await new Promise((done) => {
    execFile(process.execPath, ["scripts/build.ts"], { cwd: join(import.meta.dirname, ".."), env: {} }, (error) => {
      done(error?.code);
    });
  });
  assert.equal(code, 1);
});

test("the source makes no HTML, runs no text as code and calls only the review endpoints", async () => {
  const folder = join(import.meta.dirname, "../src");
  const source = (await Promise.all((await readdir(folder)).filter((name) => !name.endsWith(".d.ts")).map((name) => readFile(join(folder, name), "utf8")))).join("\n");
  const banned =
    /innerHTML|outerHTML|insertAdjacent|createContextualFragment|DOMParser|document\.write|\beval\b|new Function|\bimport\(|localStorage|indexedDB|storage\.(local|sync)|console\.(log|info|debug)/;
  assert.equal(banned.exec(source)?.[0], undefined);
  assert.equal(source.match(/\bfetch\(/g)?.length, 2);
  assert.deepEqual([...source.matchAll(/[`"]\/?(drafts|messages|send|auth|tasks)[/?][^`"]*[`"]/g)].map(([match]) => match).sort(), [
    "`/drafts/${encodeURIComponent(id)}/${action}`",
    "`/drafts/${encodeURIComponent(id)}`",
    "`/drafts?${params.toString()}`",
  ]);
});
