import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { read } = vi.hoisted(() => ({ read: vi.fn() }));
vi.mock("@/lib/api", () => ({ read }));

import UsagePage from "@/app/(app)/usage/page";
import { costText, monthChoices, monthDays, tokenText } from "@/lib/usage";

const TOTALS = {
  calls: 3,
  failed: 1,
  tokens: 1200,
  unknown_token_calls: 1,
  cost_usd: 0.002,
  unknown_cost_calls: 1,
  free: false,
};
const NONE = { ...TOTALS, calls: 0, failed: 0, tokens: 0, cost_usd: 0 };
const EVAL = {
  suite: "classification",
  measure: "Email category right",
  model: "openai/gpt-oss-20b",
  run_date: "2026-12-14",
  correct: 22,
  total: 25,
};
const USAGE = {
  month: "2026-12",
  current_month: "2026-12",
  messages: 7,
  cap: 50,
  totals: TOTALS,
  by_model: [{ ...TOTALS, model: "local-embed", kind: "embedding", free: true }],
  by_day: [{ ...TOTALS, day: "2026-12-03" }],
  evals: [EVAL],
};

async function page(data: object, query: { month?: string } = {}) {
  read.mockResolvedValue({ ok: true, data });
  return renderToStaticMarkup(await UsagePage({ searchParams: Promise.resolve(query) }));
}

beforeEach(() => read.mockReset());

describe("usage numbers", () => {
  it("never shows an unknown cost as 0", () => {
    expect(costText({ ...TOTALS, cost_usd: null })).toBe("Unknown");
    expect(costText(TOTALS)).toBe("$0.002, 1 call unknown");
    expect(costText({ ...TOTALS, free: true, cost_usd: 0, unknown_cost_calls: 0 })).toBe("Free");
    expect(costText({ ...TOTALS, free: true, cost_usd: 0, unknown_cost_calls: 2 })).toBe(
      "Free, 2 calls unknown",
    );
    expect(tokenText({ ...TOTALS, tokens: null })).toBe("Unknown");
    expect(tokenText(TOTALS)).toBe("1,200, 1 call unknown");
  });

  it("fills the month and lists 12 months", () => {
    expect(monthDays("2028-02", [{ day: "2028-02-29", calls: 2 }]).slice(-2)).toEqual([
      { day: "2028-02-28", calls: 0 },
      { day: "2028-02-29", calls: 2 },
    ]);
    const months = monthChoices("2027-01", "2027-01");
    expect([months.length, months[0], months[1], months[11]]).toEqual([
      12,
      "2027-01",
      "2026-12",
      "2026-02",
    ]);
    expect(monthChoices("2027-01", "2024-05").at(-1)).toBe("2024-05");
  });
});

describe("usage page", () => {
  it("shows the summary, chart, tables and eval results", async () => {
    const html = await page(USAGE);
    expect(read).toHaveBeenCalledWith("/usage");
    for (const text of [
      "Messages processed",
      "cap: 50 a month",
      "2026-12-03: 3",
      "local or baseline: free",
      "22 of 25 (88%)",
      "openai/gpt-oss-20b · run 2026-12-14",
      "synthetic test set",
    ]) {
      expect(html).toContain(text);
    }
    expect(html).not.toContain("style=");
  });

  it("says when a month is empty, and still shows the eval results", async () => {
    const html = await page({ ...USAGE, totals: NONE, by_model: [], by_day: [] });
    expect(html).toContain("No model calls in December 2026.");
    expect(html).not.toContain("<svg");
    expect(html).toContain("22 of 25");
  });

  it("asks only for a whole month, and shows what went wrong", async () => {
    await page(USAGE, { month: "2026-11" });
    expect(read).toHaveBeenLastCalledWith("/usage?month=2026-11");
    await page(USAGE, { month: "2026-11&x=1" });
    expect(read).toHaveBeenLastCalledWith("/usage");
    read.mockResolvedValue({ ok: false, message: "Something went wrong. Try again." });
    const html = renderToStaticMarkup(await UsagePage({ searchParams: Promise.resolve({}) }));
    expect(html).toContain('role="alert"');
    expect(html).toContain("Something went wrong");
  });
});
