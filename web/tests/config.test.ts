import { describe, expect, it } from "vitest";
import { apiUrl } from "@/lib/config";

describe("apiUrl", () => {
  it("takes a plain http(s) address", () => {
    expect(apiUrl({ API_URL: " http://127.0.0.1:8000/ " })).toBe("http://127.0.0.1:8000");
  });

  it.each([undefined, "", "127.0.0.1:8000", "ftp://x", "https://x.test/api", "https://u:p@x.test"])(
    "refuses %s",
    (value) => {
      expect(() => apiUrl({ API_URL: value })).toThrow("API_URL");
    },
  );
});
