import Link from "next/link";
import { ContactPanel } from "@/app/(app)/automation/contact-panel";
import { read } from "@/lib/api";
import { formatTime, isUuid, words } from "@/lib/format";
import type { ContactState, MessageDetail } from "@/lib/types";

export default async function MessagePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const message = isUuid(id)
    ? await read<MessageDetail>(`/messages/${id}`)
    : ({ ok: false, message: "Not found." } as const);
  const contact = message.ok && (await read<ContactState>(`/messages/${id}/contact`));
  return (
    <>
      <Link href="/" className="text-sm underline">
        Back to the inbox
      </Link>
      {!message.ok ? (
        <p role="alert" className="mt-4">
          {message.message}
        </p>
      ) : (
        <Message {...message.data} />
      )}
      {contact &&
        (contact.ok ? (
          <ContactPanel key={id} messageId={id} initial={contact.data} />
        ) : (
          <p role="alert" className="mt-4">
            {contact.message}
          </p>
        ))}
    </>
  );
}

function Message(message: MessageDetail) {
  return (
    <article className="mt-4">
      <h1 className="text-xl font-semibold break-words">{message.subject}</h1>
      <p className="mt-1 text-sm break-all">From {message.sender}</p>
      <p className="text-sm text-muted-foreground">
        {formatTime(message.received_at)} · {words(message.triage_status)}
      </p>
      <p className="mt-4 rounded-md border p-3 break-words whitespace-pre-wrap">{message.body}</p>
      {message.attachments.length > 0 && (
        <section className="mt-4">
          <h2 className="font-semibold">Attachments</h2>
          <ul className="mt-1 list-disc pl-5 text-sm">
            {message.attachments.map((file, index) => (
              <li key={index} className="break-all">
                {file.extraction_id ? (
                  <Link href={`/extractions/${file.extraction_id}`} className="underline">
                    {file.filename}
                  </Link>
                ) : (
                  `${file.filename} (nothing was extracted)`
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {message.draft_id ? (
        <p className="mt-4">
          <Link href={`/drafts/${message.draft_id}`} className="underline">
            Review the draft
          </Link>
        </p>
      ) : (
        <p className="mt-4 text-sm text-muted-foreground">There is no draft for this message.</p>
      )}
    </article>
  );
}
