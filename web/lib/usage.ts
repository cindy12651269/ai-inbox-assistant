import { formatCount } from "@/lib/format";
import type { UsageTotals } from "@/lib/types";

/** The API's own pattern for a month. */
export const isMonth = (value: string) => /^20\d\d-(0[1-9]|1[0-2])$/.test(value);

const dollars = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 6,
});

const calls = (count: number) => `${formatCount(count)} ${count === 1 ? "call" : "calls"}`;

/** An unknown cost is said to be unknown, never shown as $0. */
export function costText({ cost_usd, unknown_cost_calls, free }: UsageTotals): string {
  if (cost_usd === null) return "Unknown";
  const known = free ? "Free" : dollars.format(cost_usd);
  return unknown_cost_calls ? `${known}, ${calls(unknown_cost_calls)} unknown` : known;
}

export function tokenText({ tokens, unknown_token_calls }: UsageTotals): string {
  if (tokens === null) return "Unknown";
  const known = formatCount(tokens);
  return unknown_token_calls ? `${known}, ${calls(unknown_token_calls)} unknown` : known;
}

/** Every day of the month with its calls, 0 where there are none. */
export function monthDays(month: string, byDay: { day: string; calls: number }[]) {
  const [year, number] = month.split("-").map(Number);
  const count = new Date(Date.UTC(year, number, 0)).getUTCDate();
  const found = new Map(byDay.map((d) => [d.day, d.calls]));
  return Array.from({ length: count }, (_, i) => {
    const day = `${month}-${String(i + 1).padStart(2, "0")}`;
    return { day, calls: found.get(day) ?? 0 };
  });
}

/** The 12 months up to `current`, newest first, and the chosen one if it is not among them. */
export function monthChoices(current: string, chosen: string): string[] {
  const [year, number] = current.split("-").map(Number);
  const months = Array.from({ length: 12 }, (_, back) =>
    new Date(Date.UTC(year, number - 1 - back, 1)).toISOString().slice(0, 7),
  );
  return months.includes(chosen) ? months : [...months, chosen];
}
