const BASE = "http://this-site.invalid";

/** `value` as a path on this site, or "/". Guards the `next` of the sign-in page against sending
 * the reviewer somewhere else. */
export function safeNextPath(value: unknown): string {
  if (typeof value !== "string" || !value.startsWith("/")) return "/";
  const url = new URL(value, BASE);
  const path = url.pathname + url.search;
  const elsewhere = url.origin !== BASE || path.startsWith("//") || url.pathname === "/sign-in";
  return elsewhere ? "/" : path;
}

export function signInPath(next: unknown): string {
  const path = safeNextPath(next);
  return path === "/" ? "/sign-in" : `/sign-in?next=${encodeURIComponent(path)}`;
}
