import Link from "next/link";
import { read } from "@/lib/api";
import { formatCount, formatTime, words } from "@/lib/format";
import type { Billing, MessagePage } from "@/lib/types";

/** The inbox, newest first. No message text here. */
export default async function InboxPage({
  searchParams,
}: {
  searchParams: Promise<{ cursor?: string | string[] }>;
}) {
  const { cursor } = await searchParams;
  const older = typeof cursor === "string" ? cursor : null;
  const [page, billing] = await Promise.all([
    read<MessagePage>(older ? `/messages?${new URLSearchParams({ cursor: older })}` : "/messages"),
    read<Billing>("/billing"),
  ]);
  return (
    <>
      <h1 className="text-xl font-semibold">Inbox</h1>
      {billing.ok && billing.data.used >= billing.data.cap && <CapNotice {...billing.data} />}
      {!page.ok ? (
        <p role="alert" className="mt-4">
          {page.message}
        </p>
      ) : page.data.items.length === 0 ? (
        <p className="mt-4 text-muted-foreground">No messages.</p>
      ) : (
        <ul className="mt-4 divide-y rounded-md border">
          {page.data.items.map((message) => (
            <li key={message.id}>
              <Link href={`/messages/${message.id}`} className="block p-3 hover:bg-accent">
                <span className="flex flex-wrap justify-between gap-x-4 text-sm">
                  <span className="break-all">{message.sender}</span>
                  <span className="text-muted-foreground">{formatTime(message.received_at)}</span>
                </span>
                <span className="block font-medium break-words">{message.subject}</span>
                <span className="block text-sm text-muted-foreground">{state(message)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <nav aria-label="Pages" className="mt-4 flex gap-4 text-sm underline">
        {older && <Link href="/">Newest</Link>}
        {page.ok && page.data.next_cursor && (
          <Link href={`/?${new URLSearchParams({ cursor: page.data.next_cursor })}`}>Older</Link>
        )}
      </nav>
    </>
  );
}

function CapNotice({ cap, waiting }: Billing) {
  return (
    <p role="status" className="mt-4 rounded-md border p-3 text-sm">
      This month&apos;s limit of {formatCount(cap)} messages is reached.{" "}
      {formatCount(waiting)} {waiting === 1 ? "message is" : "messages are"} waiting to be processed.
      Drafts you already have can still be approved and sent.{" "}
      <Link href="/billing" className="underline">
        See billing
      </Link>
    </p>
  );
}

function state({ draft, triage_status, has_attachments }: MessagePage["items"][number]) {
  const parts = draft
    ? [`Draft ${words(draft.status)}`, `${words(draft.urgency)} urgency`]
    : [`No draft (${words(triage_status)})`];
  if (draft?.guardrail_flags.length) {
    parts.push(`flags: ${draft.guardrail_flags.map(words).join(", ")}`);
  }
  if (has_attachments) parts.push("has attachments");
  return parts.join(" · ");
}
