import type { Ref } from "react";

export function Notice({
  notice,
  ref,
}: {
  notice?: { text: string; signIn?: boolean };
  ref: Ref<HTMLParagraphElement>;
}) {
  return (
    <p ref={ref} role="status" tabIndex={-1} className="text-sm font-medium">
      {notice?.text}{" "}
      {notice?.signIn && (
        <a href="/sign-in" target="_blank" rel="noopener" className="underline">
          Sign in again in a new tab
        </a>
      )}
    </p>
  );
}
