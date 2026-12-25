import Link from "next/link";
import { Review } from "@/app/(app)/extractions/[id]/review";
import { read } from "@/lib/api";
import { isUuid } from "@/lib/format";
import type { ExtractionDetail } from "@/lib/types";

export default async function ExtractionDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const extraction = isUuid(id)
    ? await read<ExtractionDetail>(`/extractions/${id}`)
    : ({ ok: false, message: "Not found." } as const);
  return (
    <>
      <Link href="/extractions" className="text-sm underline">
        Back to the extractions
      </Link>
      {!extraction.ok ? (
        <p role="alert" className="mt-4">
          {extraction.message}
        </p>
      ) : (
        <Review key={extraction.data.id} initial={extraction.data} />
      )}
    </>
  );
}
