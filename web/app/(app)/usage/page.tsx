import Link from "next/link";
import type { ReactNode } from "react";
import { DayChart } from "@/app/(app)/usage/chart";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { read } from "@/lib/api";
import { formatCount, formatMonth } from "@/lib/format";
import type { EvalNumber, Usage, UsageTotals } from "@/lib/types";
import { costText, isMonth, monthChoices, monthDays, tokenText } from "@/lib/usage";

const SUITES: { suite: EvalNumber["suite"]; title: string }[] = [
  { suite: "classification", title: "Email classification" },
  { suite: "retrieval", title: "Knowledge base search" },
  { suite: "citation", title: "Citations in drafts" },
  { suite: "documents", title: "Document fields" },
];

/** The org's messages and model calls in one UTC month, and the eval results. */
export default async function UsagePage({
  searchParams,
}: {
  searchParams: Promise<{ month?: string | string[] }>;
}) {
  const { month } = await searchParams;
  const asked = typeof month === "string" && isMonth(month) ? month : null;
  const usage = await read<Usage>(`/usage${asked ? `?month=${asked}` : ""}`);
  if (!usage.ok) {
    return (
      <>
        <h1 className="text-xl font-semibold">Usage</h1>
        <p role="alert" className="mt-4">
          {usage.message}
        </p>
        <p className="mt-2 text-sm underline">
          <Link href="/usage">Try the current month</Link>
        </p>
      </>
    );
  }
  const { data } = usage;
  const name = formatMonth(data.month);
  return (
    <>
      <h1 className="text-xl font-semibold">Usage</h1>
      {/* A plain GET, so the month is in the address. The key resets the box with it. */}
      <form key={data.month} action="/usage" className="mt-3 flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <Label htmlFor="month">Month (UTC)</Label>
          <select
            id="month"
            name="month"
            defaultValue={data.month}
            className="block h-9 rounded-md border border-input bg-background px-2 text-sm"
          >
            {monthChoices(data.current_month, data.month).map((choice) => (
              <option key={choice} value={choice}>
                {formatMonth(choice)}
              </option>
            ))}
          </select>
        </div>
        <Button type="submit" variant="outline">
          Show
        </Button>
      </form>

      <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3">
        <Stat label="Messages processed">
          {formatCount(data.messages)}
          <span className="block text-xs font-normal text-muted-foreground">
            current plan’s cap: {formatCount(data.cap)} a month
          </span>
        </Stat>
        <Stat label="Model calls">{formatCount(data.totals.calls)}</Stat>
        <Stat label="Failed calls">{formatCount(data.totals.failed)}</Stat>
        <Stat label="Tokens">{tokenText(data.totals)}</Stat>
        <Stat label="Model cost">{costText(data.totals)}</Stat>
      </dl>

      {data.totals.calls === 0 ? (
        <p className="mt-6 text-muted-foreground">No model calls in {name}.</p>
      ) : (
        <>
          <h2 className="mt-6 font-semibold">Model calls per day</h2>
          <DayChart days={monthDays(data.month, data.by_day)} month={name} />
          <CallTable
            caption="Model calls by day"
            first="Day"
            rows={data.by_day.map((d) => ({ key: d.day, label: <span className="whitespace-nowrap">{d.day}</span>, totals: d }))}
          />
          <p className="mt-1 text-xs text-muted-foreground">Days without calls are left out.</p>
          <h2 className="mt-6 font-semibold">By model</h2>
          <CallTable
            caption="Model calls by model"
            first="Model"
            rows={data.by_model.map((m) => ({
              key: `${m.model} ${m.kind}`,
              label: (
                <>
                  {m.model}
                  <span className="block text-xs text-muted-foreground">
                    {m.kind === "llm" ? "language model" : "embeddings"}
                    {m.free && " · local or baseline: free"}
                  </span>
                </>
              ),
              totals: m,
            }))}
          />
        </>
      )}

      <h2 className="mt-8 font-semibold">Eval accuracy</h2>
      <p className="text-sm text-muted-foreground">
        Measured on a synthetic test set, not on your organization’s mail. It does not change with
        the month.
      </p>
      {SUITES.map(({ suite, title }) => (
        <section key={suite} className="mt-3">
          <h3 className="text-sm font-medium">{title}</h3>
          <ul aria-label={title} className="mt-1 divide-y rounded-md border text-sm">
            {data.evals
              .filter((n) => n.suite === suite)
              .map((n) => (
                <li key={`${n.model} ${n.measure}`} className="p-2 break-words">
                  <span className="flex flex-wrap justify-between gap-x-4">
                    <span>{n.measure}</span>
                    <span className="font-medium">
                      {n.correct} of {n.total} ({Math.round((100 * n.correct) / n.total)}%)
                    </span>
                  </span>
                  <span className="block text-muted-foreground">
                    {n.model} · run {n.run_date}
                  </span>
                </li>
              ))}
          </ul>
        </section>
      ))}
    </>
  );
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="rounded-md border p-3">
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold break-words">{children}</dd>
    </div>
  );
}

function CallTable({
  caption,
  first,
  rows,
}: {
  caption: string;
  first: string;
  rows: { key: string; label: ReactNode; totals: UsageTotals }[];
}) {
  return (
    // Focusable, so that a keyboard can scroll it where it does not fit.
    <div role="region" aria-label={caption} tabIndex={0} className="mt-2 overflow-x-auto">
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b">
            {[first, "Calls", "Failed", "Tokens", "Cost"].map((head) => (
              <th key={head} scope="col" className="py-1 pr-2 font-medium">
                {head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y align-top tabular-nums">
          {rows.map(({ key, label, totals }) => (
            <tr key={key}>
              <th scope="row" className="py-1 pr-2 font-normal break-all">
                {label}
              </th>
              <td className="py-1 pr-2">{formatCount(totals.calls)}</td>
              <td className="py-1 pr-2">{formatCount(totals.failed)}</td>
              <td className="py-1 pr-2">{tokenText(totals)}</td>
              <td className="py-1">{costText(totals)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
