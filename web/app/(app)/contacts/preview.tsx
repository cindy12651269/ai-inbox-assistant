import type { ReactNode } from "react";
import { columnName, consentChanges, errorText, warnings } from "@/lib/contact-import";
import type { ImportPreview, ImportRow } from "@/lib/types";

/** What the import would do. Everything from the file is shown as plain text. */
export function PreviewResult({
  preview: { counts, rows, errors, empty_rows, ignored_columns },
  columns,
}: {
  preview: ImportPreview;
  columns: string[];
}) {
  const valid = counts.new + counts.updated + counts.unchanged;
  const notes = [...consentChanges(counts), ...warnings(counts)];
  return (
    <>
      <dl className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
        {[
          ["New", counts.new],
          ["Updated", counts.updated],
          ["Unchanged", counts.unchanged],
          ["Rows with errors", counts.invalid],
        ].map(([label, count]) => (
          <div key={label} className="rounded-md border p-2">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="text-lg font-semibold tabular-nums">{count.toLocaleString("en-US")}</dd>
          </div>
        ))}
      </dl>
      <ul aria-label="What changes" className="list-disc space-y-1 pl-5 text-sm">
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
        {ignored_columns.length > 0 && (
          <li className="break-words">
            Not imported: {ignored_columns.map((c) => columnName(columns, c)).join(", ")}.
          </li>
        )}
        {empty_rows > 0 && <li>Empty rows skipped: {empty_rows.toLocaleString("en-US")}.</li>}
      </ul>

      {rows.length > 0 && (
        <>
          <h3 className="text-sm font-semibold">
            {rows.length < valid
              ? `The first ${rows.length} contacts, as they will be stored`
              : "The contacts, as they will be stored"}
          </h3>
          <Table
            name="Contacts as they will be stored"
            heads={["Row", "Result", "Email", "Consent", "Name", "Phone", "Last interaction", "Time zone"]}
          >
            {rows.map((row) => (
              <tr key={row.row}>
                <Cell>{row.row}</Cell>
                <Cell>{row.outcome}</Cell>
                <Cell>{row.email}</Cell>
                <Cell>{consent(row)}</Cell>
                <Cell>{row.name ?? "–"}</Cell>
                <Cell>{row.phone ?? "–"}</Cell>
                <Cell>{row.last_interaction_on ?? "–"}</Cell>
                <Cell>{row.timezone}</Cell>
              </tr>
            ))}
          </Table>
        </>
      )}

      {errors.length > 0 && (
        <>
          <h3 className="text-sm font-semibold">Rows with errors, which will not be imported</h3>
          <Table name="Rows with errors" heads={["Row", "Column", "Problem", "Asks to stop"]}>
            {errors.map((error) => (
              <tr key={`${error.row} ${error.column} ${error.reason}`}>
                <Cell>{error.row}</Cell>
                <Cell>{error.column === null ? "Whole row" : columnName(columns, error.column)}</Cell>
                <Cell>{errorText(error)}</Cell>
                <Cell>
                  {error.asks_to_stop ? <strong>Yes: holds a “no” or an opt-out</strong> : "–"}
                </Cell>
              </tr>
            ))}
          </Table>
        </>
      )}
    </>
  );
}

function consent(row: ImportRow): string {
  if (row.opted_out) return "opted out of everything";
  const lost = row.lost.length > 0 && `loses ${row.lost.join(", ")}`;
  const before = row.revoked.filter((channel) => !row.lost.includes(channel));
  const kept = before.length > 0 && `taken back: ${before.join(", ")}`;
  return [row.consents.join(", ") || "none", lost, kept].filter(Boolean).join("; ");
}

/** Scrolls by itself, with the keyboard too, so that the page never scrolls sideways. */
function Table({ name, heads, children }: { name: string; heads: string[]; children: ReactNode }) {
  return (
    <div
      role="region"
      aria-label={name}
      tabIndex={0}
      className="max-h-96 overflow-auto rounded-md border"
    >
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{name}</caption>
        <thead>
          <tr className="border-b">
            {heads.map((head) => (
              <th key={head} scope="col" className="p-2 font-medium whitespace-nowrap">
                {head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y align-top">{children}</tbody>
      </table>
    </div>
  );
}

function Cell({ children }: { children: ReactNode }) {
  return <td className="max-w-64 min-w-12 p-2 break-words">{children}</td>;
}
