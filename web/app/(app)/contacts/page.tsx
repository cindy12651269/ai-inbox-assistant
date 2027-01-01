import { OrgPauseControl } from "@/app/(app)/automation/org-control";
import { ContactImport } from "@/app/(app)/contacts/import";
import { read } from "@/lib/api";
import type { Automation, Me } from "@/lib/types";

/** The pause for the whole org, and the import. What each role is offered here, the API decides. */
export default async function ContactsPage() {
  const [me, automation] = await Promise.all([read<Me>("/me"), read<Automation>("/automation")]);
  return (
    <>
      <h1 className="text-xl font-semibold">Contacts</h1>
      <p className="text-sm text-muted-foreground">
        Replies are sent only to contacts who agreed to it.
      </p>
      {automation.ok ? (
        <OrgPauseControl initial={automation.data} />
      ) : (
        <p role="alert" className="mt-4">
          {automation.message}
        </p>
      )}
      {!me.ok ? (
        <p role="alert" className="mt-4">
          {me.message}
        </p>
      ) : me.data.role === "owner" ? (
        <ContactImport />
      ) : (
        <p className="mt-4">Only an owner of the organization can import contacts.</p>
      )}
    </>
  );
}
