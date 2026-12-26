import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { read } from "@/lib/api";
import { formatTime, words } from "@/lib/format";
import type { AuditPage, AuditRow } from "@/lib/types";

/** The API's own limits for the two filters; both match exactly. */
const FILTERS = [
  { name: "action", label: "Action", max: 64, example: "send.success" },
  { name: "entity", label: "Entity", max: 255, example: "draft:…" },
] as const;

/** The org's audit trail, newest first, as the API shows it: no text of any message or model. */
export default async function AuditLogPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const query = await searchParams;
  const filters: Record<string, string> = {};
  for (const { name, max } of FILTERS) {
    const value = query[name];
    if (typeof value === "string" && value.trim()) filters[name] = value.trim().slice(0, max);
  }
  const older = typeof query.cursor === "string" ? query.cursor : null;
  const sent = new URLSearchParams(older ? { ...filters, cursor: older } : filters).toString();
  const page = await read<AuditPage>(`/audit${sent && `?${sent}`}`);
  const newest = new URLSearchParams(filters).toString();
  return (
    <>
      <h1 className="text-xl font-semibold">Audit log</h1>
      {/* A plain GET, so the filters are in the address. The key resets the boxes with it. */}
      <form key={newest} action="/audit" className="mt-3 flex flex-wrap items-end gap-2">
        {FILTERS.map(({ name, label, max, example }) => (
          <div key={name} className="min-w-0 flex-1 basis-48 space-y-1">
            <Label htmlFor={name}>{label}</Label>
            <Input
              id={name}
              name={name}
              maxLength={max}
              placeholder={example}
              defaultValue={filters[name] ?? ""}
            />
          </div>
        ))}
        <Button type="submit" variant="outline">
          Filter
        </Button>
        {newest && (
          <Link href="/audit" className="self-center text-sm underline">
            Clear
          </Link>
        )}
      </form>
      {!page.ok ? (
        <p role="alert" className="mt-4">
          {page.message}
        </p>
      ) : page.data.items.length === 0 ? (
        <p className="mt-4 text-muted-foreground">Nothing here.</p>
      ) : (
        <ul aria-label="Audit entries" className="mt-4 divide-y rounded-md border">
          {page.data.items.map((row) => (
            <Entry key={row.id} row={row} />
          ))}
        </ul>
      )}
      <nav aria-label="Pages" className="mt-4 flex gap-4 text-sm underline">
        {older && <Link href={newest ? `/audit?${newest}` : "/audit"}>Newest</Link>}
        {page.ok && page.data.next_cursor && (
          <Link
            href={`/audit?${new URLSearchParams({ ...filters, cursor: page.data.next_cursor })}`}
          >
            Older
          </Link>
        )}
      </nav>
    </>
  );
}

function Entry({ row }: { row: AuditRow }) {
  const usage = [
    row.model,
    row.tokens !== null && `${row.tokens} tokens`,
    row.cost_usd !== null && `$${row.cost_usd}`,
    row.latency_ms !== null && `${row.latency_ms} ms`,
  ].filter(Boolean);
  const details = Object.entries(row.details);
  return (
    <li className="p-3 text-sm break-all">
      <span className="flex flex-wrap justify-between gap-x-4">
        <span className="font-medium">{row.action}</span>
        <span className="text-muted-foreground">{formatTime(row.created_at)}</span>
      </span>
      <span className="block">{row.entity}</span>
      <span className="block text-muted-foreground">by {row.actor}</span>
      {usage.length > 0 && (
        <span className="block text-muted-foreground">{usage.join(" · ")}</span>
      )}
      {details.length > 0 && (
        <span className="block">
          {details
            .map(([key, value]) => `${words(key)}: ${shown(value)}`)
            .join(" · ")}
        </span>
      )}
    </li>
  );
}

function shown(value: AuditRow["details"][string]) {
  if (Array.isArray(value)) return value.length ? value.map(words).join(", ") : "none";
  if (typeof value === "boolean") return value ? "yes" : "no";
  return typeof value === "string" ? words(value) : String(value);
}
