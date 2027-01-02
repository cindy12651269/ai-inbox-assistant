import "server-only";

/** Where the page to go to after the sign-in waits, so that it is not part of the callback URL. */
export const NEXT_COOKIE = "ms-next";

/** The same for an emailed link. Which of the two is there also says how the sign-in was started. */
export const LINK_NEXT_COOKIE = "link-next";

/** An answer of the two sign-in routes: never cached. */
export const noStore = (status: number, body: string | null = null, location?: string) =>
  new Response(body, {
    status,
    headers: {
      "Cache-Control": "no-store",
      ...(body ? { "Content-Type": "text/plain; charset=utf-8" } : {}),
      ...(location ? { Location: location } : {}),
    },
  });
