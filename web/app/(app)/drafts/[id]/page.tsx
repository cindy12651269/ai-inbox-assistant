import Link from "next/link";
import { Review } from "@/app/(app)/drafts/[id]/review";
import { read } from "@/lib/api";
import { formatTime, isUuid, words } from "@/lib/format";
import type { DraftDetail } from "@/lib/types";

export default async function DraftPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const draft = isUuid(id)
    ? await read<DraftDetail>(`/drafts/${id}`)
    : ({ ok: false, message: "Not found." } as const);
  if (!draft.ok) {
    return (
      <>
        <Link href="/" className="text-sm underline">
          Back to the inbox
        </Link>
        <p role="alert" className="mt-4">
          {draft.message}
        </p>
      </>
    );
  }
  const { message, category, urgency, model } = draft.data;
  const me = await read<{ mail_provider: string }>("/me");
  // If it cannot be told, say mail is real: the safe way to be wrong.
  const realMail = !me.ok || me.data.mail_provider !== "fake";
  // IMAP cannot show that a message was not sent, so the API refuses that answer.
  const canSayNotSent = me.ok && me.data.mail_provider !== "imap";
  return (
    <>
      <Link href={`/messages/${message.id}`} className="text-sm underline">
        Back to the message
      </Link>
      <h1 className="mt-4 text-xl font-semibold break-words">Reply to: {message.subject}</h1>
      <p className="text-sm break-all">From {message.sender}</p>
      <p className="text-sm text-muted-foreground">
        {formatTime(message.received_at)} · {words(category)} · {words(urgency)} urgency · drafted by{" "}
        {model}
      </p>
      <details className="mt-3 rounded-md border p-3">
        <summary>The message</summary>
        <p className="mt-2 break-words whitespace-pre-wrap">{message.body}</p>
      </details>
      <Review key={draft.data.id} initial={draft.data} realMail={realMail} canSayNotSent={canSayNotSent} />
    </>
  );
}
