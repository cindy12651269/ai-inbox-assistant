import "server-only";

/** Where the review API is. Read on the server only: the browser never calls the API. */
export function apiUrl(env: Record<string, string | undefined> = process.env): string {
  const value = env.API_URL?.trim();
  const url = value && URL.canParse(value) ? new URL(value) : null;
  const plain = url && url.pathname === "/" && !url.search && !url.hash && !url.username;
  if (!url || !plain || !["http:", "https:"].includes(url.protocol)) {
    throw new Error("API_URL must be the API's http(s) address, with no path");
  }
  return url.origin;
}
