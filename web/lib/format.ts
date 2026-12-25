/** UTC, so the same text is shown wherever the server runs. */
export function formatTime(iso: string): string {
  const time = new Date(iso);
  return Number.isNaN(time.getTime())
    ? iso
    : `${time.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** "send_failed" as "send failed". */
export const words = (value: string) => value.replaceAll("_", " ");

/** An id from the address bar may go into an API path only if it is a UUID. */
export const isUuid = (value: string) =>
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
