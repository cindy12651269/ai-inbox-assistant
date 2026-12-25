import Link from "next/link";
import { read } from "@/lib/api";
import { formatTime, words } from "@/lib/format";
import type { ExtractionPage } from "@/lib/types";

const STATUSES = ["needs_review", "validated", "approved", "corrected", "rejected"];

/** The extractions of one status, oldest first: the review queue by default. */
export default async function ExtractionsPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string | string[]; cursor?: string | string[] }>;
}) {
  const query = await searchParams;
  const status = STATUSES.find((s) => s === query.status) ?? "needs_review";
  const later = typeof query.cursor === "string" ? query.cursor : null;
  const page = await read<ExtractionPage>(
    `/extractions?${new URLSearchParams(later ? { status, cursor: later } : { status })}`,
  );
  return (
    <>
      <h1 className="text-xl font-semibold">Extractions</h1>
      <nav aria-label="Status" className="mt-3 flex flex-wrap gap-4 text-sm">
        {STATUSES.map((s) => (
          <Link
            key={s}
            href={`/extractions?status=${s}`}
            aria-current={s === status ? "page" : undefined}
            className={s === status ? "font-semibold" : "underline"}
          >
            {words(s)}
          </Link>
        ))}
      </nav>
      {!page.ok ? (
        <p role="alert" className="mt-4">
          {page.message}
        </p>
      ) : page.data.items.length === 0 ? (
        <p className="mt-4 text-muted-foreground">Nothing here.</p>
      ) : (
        <ul className="mt-4 divide-y rounded-md border">
          {page.data.items.map((item) => (
            <li key={item.id}>
              <Link href={`/extractions/${item.id}`} className="block p-3 hover:bg-accent">
                <span className="flex flex-wrap justify-between gap-x-4 text-sm">
                  <span className="font-medium">{words(item.doc_type)}</span>
                  <span className="text-muted-foreground">{formatTime(item.created_at)}</span>
                </span>
                <span className="block text-sm text-muted-foreground">
                  {item.issues.length === 0
                    ? "No issues"
                    : item.issues.map((i) => `${words(i.field)}: ${words(i.problem)}`).join(" · ")}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <nav aria-label="Pages" className="mt-4 flex gap-4 text-sm underline">
        {later && <Link href={`/extractions?status=${status}`}>Oldest</Link>}
        {page.ok && page.data.next_cursor && (
          <Link
            href={`/extractions?${new URLSearchParams({ status, cursor: page.data.next_cursor })}`}
          >
            Later
          </Link>
        )}
      </nav>
    </>
  );
}
