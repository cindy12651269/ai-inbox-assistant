import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi } = vi.hoisted(() => ({ callApi: vi.fn() }));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

import { type NoticeKind, setNotice } from "@/app/(app)/notices/actions";
import { NoticesControl } from "@/app/(app)/notices/control";
import type { Notices } from "@/lib/types";

const off: Notices = {
  ...{ configured: true, invoice: false, digest: false, may_have_invoice: true },
  ...{ address: null, sign_in_address: "ana@example.com", digest_hour: 8 },
};
const html = (change: Partial<Notices> = {}) =>
  renderToStaticMarkup(createElement(NoticesControl, { initial: { ...off, ...change } }));

beforeEach(() => callApi.mockReset());

describe("the call", () => {
  it("names the notice and nothing about who it is for", async () => {
    callApi.mockResolvedValue({ ok: true, data: { ...off, digest: true } });
    expect(await setNotice("digest", true)).toMatchObject({ kind: "done" });
    const [path, init] = callApi.mock.calls[0];
    expect([path, init.method, JSON.parse(init.body)]).toEqual([
      ...["/notices/digest", "PUT"],
      { on: true },
    ]);
  });

  it("is not made for another path", async () => {
    await setNotice("../orgs" as NoticeKind, true);
    expect(callApi).not.toHaveBeenCalled();
  });

  it("says why it was refused, and how it is now", async () => {
    callApi.mockResolvedValueOnce({ ok: false, status: 409, body: { detail: "only an owner" } });
    callApi.mockResolvedValueOnce({ ok: true, data: off });
    const result = await setNotice("invoice", true);
    expect(result).toEqual({ kind: "problem", message: "Refused: only an owner.", state: off });
  });
});

describe("the page", () => {
  it("shows that all are off, and where they would go", () => {
    expect(html()).toContain("All are off");
    expect(html()).toContain("ana@example.com");
    expect(html()).toContain("Turn on daily digest");
    expect(html()).toContain("at 08:00 UTC");
  });

  it("offers a reviewer no invoice notices, but a way out", () => {
    expect(html({ may_have_invoice: false })).not.toContain("Turn on invoice notices");
    const before = { may_have_invoice: false, invoice: true, address: "ana@example.com" };
    expect(html(before)).toContain("Turn off invoice notices");
  });

  it("says that email is not set up, and still lets one turn off", () => {
    const text = html({
      ...{ configured: false, digest_hour: null, digest: true, address: "ana@example.com" },
    });
    expect(text).toContain("Email is not set up on this server");
    expect(text).toContain("Turn off daily digest");
    expect(text).not.toContain("Turn on");
  });

  it("says when the sign-in's address is another one by now", () => {
    expect(html({ digest: true, address: "old@example.com" })).toContain("You now sign in with");
    expect(html({ digest: true, address: "ana@example.com" })).not.toContain("You now sign in");
  });

  it("escapes an address", () => {
    expect(html({ sign_in_address: "<b>@example.com" })).toContain("&lt;b&gt;@example.com");
  });
});
