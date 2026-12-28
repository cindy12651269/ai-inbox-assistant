import { describe, expect, it } from "vitest";
import { safeNextPath, signInPath } from "@/lib/next-path";

describe("safeNextPath", () => {
  it("keeps a path on this site with its query", () => {
    expect(safeNextPath("/messages/1?tab=a")).toBe("/messages/1?tab=a");
    expect(signInPath("/messages/1")).toBe("/sign-in?next=%2Fmessages%2F1");
  });

  it.each([
    undefined,
    ["/a"],
    "",
    "messages",
    "https://evil.test/",
    "//evil.test",
    "/\\evil.test",
    "/\t/evil.test",
    "/.//evil.test",
    "/sign-in?next=/a",
    "/sign-up",
  ])("turns %j into /", (value) => {
    expect(safeNextPath(value)).toBe("/");
    expect(signInPath(value)).toBe("/sign-in");
  });
});
