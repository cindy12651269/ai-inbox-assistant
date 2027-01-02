import { NoticesControl } from "@/app/(app)/notices/control";
import { read } from "@/lib/api";
import type { Notices } from "@/lib/types";

/** The signed-in member's own emails from us. Every email links here. */
export default async function NoticesPage() {
  const notices = await read<Notices>("/notices");
  return (
    <>
      <h1 className="text-xl font-semibold">Notices</h1>
      <p className="text-sm text-muted-foreground">
        Emails from AI Inbox to you. Only you see and change these, and they never name a customer.
      </p>
      {notices.ok ? (
        <NoticesControl initial={notices.data} />
      ) : (
        <p role="alert" className="mt-4">
          {notices.message}
        </p>
      )}
    </>
  );
}
