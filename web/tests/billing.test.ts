import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { read, callApi } = vi.hoisted(() => ({ read: vi.fn(), callApi: vi.fn() }));
vi.mock("@/lib/api", () => ({
  read,
  callApi,
  problemMessage: (status: number) => `problem ${status}`,
}));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect:${to}`);
  },
}));

import { openCheckout, openPortal } from "@/app/(app)/billing/actions";
import BillingPage from "@/app/(app)/billing/page";

const FREE = {
  plan: "free",
  status: null,
  used: 3,
  cap: 50,
  period: "2026-12",
  waiting: 0,
  configured: true,
  can_upgrade: true,
  can_manage: false,
};
const PRO = { ...FREE, plan: "pro", status: "active", cap: 1000, can_upgrade: false };

async function page(role: string, plan: object, query: { checkout?: string } = {}) {
  read.mockImplementation(async (path: string) => ({
    ok: true,
    data: path === "/me" ? { role } : plan,
  }));
  return renderToStaticMarkup(await BillingPage({ searchParams: Promise.resolve(query) }));
}

beforeEach(() => {
  read.mockReset();
  callApi.mockReset();
});

describe("billing page", () => {
  it("offers an owner the upgrade, and shows the plan, use and month", async () => {
    const html = await page("owner", FREE);
    expect(html).toContain("3 of 50 used");
    expect(html).toContain("December 2026 (UTC)");
    expect(html).toContain("Upgrade to Pro");
    expect(html).not.toContain("Manage subscription");
  });

  it("offers an owner on Pro the portal", async () => {
    const html = await page("owner", { ...PRO, can_manage: true });
    expect(html).toContain("3 of 1,000 used");
    expect(html).toContain("Manage subscription");
    expect(html).not.toContain("Upgrade to Pro");
  });

  it("shows a reviewer the plan and no button", async () => {
    const html = await page("reviewer", { ...FREE, can_manage: true });
    expect(html).toContain("3 of 50 used");
    expect(html).toContain("Only an owner can change the plan.");
    expect(html).not.toContain("<button");
  });

  it("shows the plan without buttons when billing is not set up", async () => {
    const unset = { ...FREE, configured: false, can_upgrade: false };
    const html = await page("owner", unset);
    expect(html).toContain("3 of 50 used");
    expect(html).toContain("not set up");
    expect(html).not.toContain("<button");
  });

  it("does not claim Pro on the way back from Checkout", async () => {
    const html = await page("owner", FREE, { checkout: "success" });
    expect(html).toContain("being confirmed");
    expect(html).toContain("<dd>Free</dd>");
    expect(html).not.toContain("<dd>Pro</dd>");
  });

  it("says nothing of confirming once the plan is Pro", async () => {
    const html = await page("owner", PRO, { checkout: "success" });
    expect(html).toContain("<dd>Pro</dd>");
    expect(html).not.toContain("being confirmed");
  });
});

describe("billing actions", () => {
  it.each([
    [openCheckout, "/billing/checkout", "https://checkout.stripe.com/c/pay/cs_1"],
    [openPortal, "/billing/portal", "https://billing.stripe.com/p/session/x"],
  ])("goes to the URL the API answered", async (action, path, url) => {
    callApi.mockResolvedValue({ ok: true, data: { url } });
    await expect(action()).rejects.toThrow(`redirect:${url}`);
    expect(callApi).toHaveBeenCalledWith(path, { method: "POST" });
  });

  it.each([
    [403, undefined, "Only an owner can change the plan."],
    [409, { detail: "this organization is already on Pro" }, "Not now: this organization is"],
    [502, { detail: "x" }, "Stripe could not be reached"],
    [503, { detail: "x" }, "Billing is not available"],
    [500, undefined, "problem 500"],
  ])("explains a %i", async (status, body, words) => {
    callApi.mockResolvedValue({ ok: false, status, body });
    expect((await openCheckout()).message).toContain(words);
  });
});
