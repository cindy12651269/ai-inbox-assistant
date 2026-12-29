import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import { contentSecurityPolicy } from "@/lib/csp";
import { proxy } from "@/proxy";

describe("Content-Security-Policy", () => {
  it("allows scripts and styles only with the nonce", () => {
    const policy = contentSecurityPolicy("abc");
    expect(policy).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic';");
    expect(policy).toContain("style-src 'self' 'nonce-abc';");
    expect(policy).not.toContain("unsafe-");
    expect(policy).toContain("frame-ancestors 'none'");
  });

  it("lets a form reach this site and Stripe's two pages, and no other", () => {
    const directive = contentSecurityPolicy("abc")
      .split("; ")
      .find((part) => part.startsWith("form-action"));
    expect(directive).toBe(
      "form-action 'self' https://checkout.stripe.com https://billing.stripe.com",
    );
  });

  it("is on every response, with a new nonce each time", async () => {
    const nonce = async () =>
      (await proxy(new NextRequest("http://localhost/")))
        .headers.get("Content-Security-Policy")
        ?.match(/'nonce-([^']+)'/)?.[1];
    const first = await nonce();
    expect(first).toBeTruthy();
    expect(await nonce()).not.toBe(first);
  });
});
