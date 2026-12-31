import { ContactImport } from "@/app/(app)/contacts/import";
import { read } from "@/lib/api";
import type { Me } from "@/lib/types";

/** Only the import for now. Only an owner is offered it; the API decides. */
export default async function ContactsPage() {
  const me = await read<Me>("/me");
  return (
    <>
      <h1 className="text-xl font-semibold">Contacts</h1>
      <p className="text-sm text-muted-foreground">
        Replies are sent only to contacts who agreed to it.
      </p>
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
