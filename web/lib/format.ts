/** UTC, so the same text is shown wherever the server runs. */
export function formatTime(iso: string): string {
  const time = new Date(iso);
  return Number.isNaN(time.getTime())
    ? iso
    : `${time.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** 1000 as "1,000". */
export const formatCount = (value: number) => value.toLocaleString("en-US");

/** "2026-12" as "December 2026". */
export function formatMonth(period: string): string {
  const time = new Date(`${period}-01T00:00:00Z`);
  return Number.isNaN(time.getTime())
    ? period
    : time.toLocaleDateString("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
}

/** "send_failed" as "send failed". */
export const words = (value: string) => value.replaceAll("_", " ");

/** An id from the address bar may go into an API path only if it is a UUID. */
export const isUuid = (value: string) =>
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
