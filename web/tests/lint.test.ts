import { ESLint } from "eslint";
import { describe, expect, it } from "vitest";

describe("lint", () => {
  it.each([
    'export const A = () => <div dangerouslySetInnerHTML={{ __html: "x" }} />;',
    'export const props = { dangerouslySetInnerHTML: { __html: "x" } };',
  ])("refuses raw HTML: %s", async (code) => {
    const [result] = await new ESLint().lintText(code, { filePath: "app/example.tsx" });
    expect(result.messages.map((m) => m.ruleId)).toContain("no-restricted-syntax");
  }, 30_000);
});
