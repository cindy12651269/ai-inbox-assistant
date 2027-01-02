"use client";

import { type ReactNode, useRef, useState } from "react";
import { Button } from "@/components/ui/button";

/** A button that asks first, in the browser's own modal dialog (it traps focus, and Escape
 * closes it). Cancel is the button that has the focus. */
export function Confirm({
  label,
  title,
  confirm,
  disabled,
  variant,
  onConfirm,
  children,
}: {
  label: string;
  title: string;
  confirm: string;
  disabled?: boolean;
  variant?: "default" | "outline";
  onConfirm: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false); // closed, it holds none of the text
  const close = () => dialog.current?.close();
  return (
    <>
      <Button
        variant={variant}
        disabled={disabled}
        onClick={() => {
          setOpen(true);
          dialog.current?.showModal();
        }}
      >
        {label}
      </Button>
      <dialog
        ref={dialog}
        aria-label={title}
        // The event comes late: by then the dialog may have been opened again.
        onClose={() => setOpen(dialog.current?.open ?? false)}
        className="m-auto w-[min(36rem,calc(100%-2rem))] rounded-md border p-4 backdrop:bg-black/40"
      >
        <h2 className="font-semibold">{title}</h2>
        <div className="mt-3 space-y-2 text-sm">{open && children}</div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" autoFocus onClick={close}>
            Cancel
          </Button>
          <Button
            onClick={() => {
              close();
              onConfirm();
            }}
          >
            {confirm}
          </Button>
        </div>
      </dialog>
    </>
  );
}
