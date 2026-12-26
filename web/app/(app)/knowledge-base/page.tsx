import Link from "next/link";
import { Upload } from "@/app/(app)/knowledge-base/upload";
import { read } from "@/lib/api";
import { formatTime } from "@/lib/format";
import type { KbDocumentPage, Me } from "@/lib/types";

/** The org's documents, newest first. Only an owner is offered the upload; the API decides. */
export default async function KnowledgeBasePage({
  searchParams,
}: {
  searchParams: Promise<{ cursor?: string | string[] }>;
}) {
  const { cursor } = await searchParams;
  const older = typeof cursor === "string" ? cursor : null;
  const [me, page] = await Promise.all([
    read<Me>("/me"),
    read<KbDocumentPage>(`/kb/documents${older ? `?${new URLSearchParams({ cursor: older })}` : ""}`),
  ]);
  return (
    <>
      <h1 className="text-xl font-semibold">Knowledge base</h1>
      <p className="text-sm text-muted-foreground">Draft replies cite these documents.</p>
      {me.ok && me.data.role === "owner" && <Upload />}
      {!page.ok ? (
        <p role="alert" className="mt-4">
          {page.message}
        </p>
      ) : page.data.items.length === 0 ? (
        <p className="mt-4 text-muted-foreground">No documents.</p>
      ) : (
        <ul aria-label="Documents" className="mt-4 divide-y rounded-md border">
          {page.data.items.map((item) => (
            <li key={item.id} className="p-3 text-sm">
              <span className="block font-medium break-all">{item.name}</span>
              <span className="block text-muted-foreground">
                First added {formatTime(item.created_at)} · {item.chunks}{" "}
                {item.chunks === 1 ? "chunk" : "chunks"}
              </span>
            </li>
          ))}
        </ul>
      )}
      <nav aria-label="Pages" className="mt-4 flex gap-4 text-sm underline">
        {older && <Link href="/knowledge-base">Newest</Link>}
        {page.ok && page.data.next_cursor && (
          <Link href={`/knowledge-base?${new URLSearchParams({ cursor: page.data.next_cursor })}`}>
            Older
          </Link>
        )}
      </nav>
    </>
  );
}
