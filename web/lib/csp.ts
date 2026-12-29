/** The Content-Security-Policy of every page. Scripts and styles run only with this request's nonce.
 * `dev` allows what `next dev` needs and is never true in a build. */
export function contentSecurityPolicy(nonce: string, dev = false): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    dev ? "style-src 'self' 'unsafe-inline'" : `style-src 'self' 'nonce-${nonce}'`,
    "img-src 'self' data:",
    "font-src 'self'",
    // The browser never calls the API, so nothing but this site.
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    // A form sent without script follows the redirect to Stripe's two pages (billing).
    "form-action 'self' https://checkout.stripe.com https://billing.stripe.com",
    "frame-ancestors 'none'",
  ].join("; ");
}
