import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));
vi.mock("next/navigation", () => ({ usePathname: () => "/" }));

import { changeContact, type ContactAction, setOrgPause } from "@/app/(app)/automation/actions";
import { PauseBanner } from "@/app/(app)/automation/banner";
import { ContactPanel } from "@/app/(app)/automation/contact-panel";
import { OrgPauseControl } from "@/app/(app)/automation/org-control";
import type { Automation, ContactState } from "@/lib/types";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const running: Automation = {
  ...{ paused: false, changed_by: null, changed_by_you: false, changed_at: null },
  ...{ version: 0, may_resume: true },
};
const paused: Automation = {
  ...running,
  ...{ paused: true, changed_by: ID, changed_at: "2027-01-01T10:00:00Z", version: 3 },
};
const contact: ContactState = {
  ...{ email: "<b>ana</b>@example.com", known: true, consents: ["email", "sms"], revoked: [] },
  ...{ opted_out: false, paused: false, paused_by: null, paused_by_you: false, paused_at: null },
};

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("the calls", () => {
  it("name the version the page showed", async () => {
    callApi.mockResolvedValue({ ok: true, data: paused });
    expect(await setOrgPause(true, 2)).toEqual({ kind: "done", state: paused });
    expect(await setOrgPause(false, 3)).toMatchObject({ kind: "done" });
    expect(callApi.mock.calls.map(([path, init]) => [path, JSON.parse(init.body)])).toEqual([
      ["/automation/pause", { expected_version: 2 }],
      ["/automation/resume", { expected_version: 3 }],
    ]);
    expect(revalidatePath).toHaveBeenCalledWith("/", "layout");
  });

  it("say why a stale page changed nothing, and show how it is now", async () => {
    callApi.mockResolvedValueOnce({ ok: false, status: 409, body: { detail: "it changed" } });
    callApi.mockResolvedValueOnce({ ok: true, data: paused });
    const result = await setOrgPause(false, 1);
    expect(result).toEqual({ kind: "problem", message: "Refused: it changed.", state: paused });
    expect(callApi).toHaveBeenCalledTimes(2); // the change is not tried again
  });

  it.each([500, 503])("claim nothing after a %i", async (status) => {
    callApi.mockResolvedValue({ ok: false, status });
    expect(await changeContact(ID, "opt-out")).toEqual({
      kind: "problem",
      message: "No clear answer: it may or may not have worked.",
      state: null,
    });
    expect(callApi.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it("report an ended sign-in", async () => {
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await changeContact(ID, "pause")).toEqual({ kind: "signed-out" });
  });

  it("call nothing for another path than the three", async () => {
    await changeContact("x/../y", "pause");
    await changeContact(ID, "../../automation/resume" as ContactAction);
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("the banner", () => {
  const html = (initial: Automation | null) =>
    renderToStaticMarkup(createElement(PauseBanner, { initial }));

  it("says who paused and when, and is an empty live region otherwise", () => {
    expect(html(paused)).toContain("by member 0b4f1c1e, since 2027-01-01 10:00 UTC.");
    expect(html({ ...paused, changed_by_you: true })).toContain("by you, since");
    expect(html(running)).toMatch(/^<div role="status"[^>]*><\/div>$/);
  });

  it("does not pass off an unknown state as running", () => {
    expect(html(null)).toContain("could not be checked");
  });
});

describe("the controls", () => {
  const org = (initial: Automation) =>
    renderToStaticMarkup(createElement(OrgPauseControl, { initial }));
  const panel = (change: Partial<ContactState> = {}) =>
    renderToStaticMarkup(
      createElement(ContactPanel, { messageId: ID, initial: { ...contact, ...change } }),
    );

  it("offer a resume to an owner only", () => {
    expect(org(running)).toContain("Pause all sending…");
    expect(org(paused)).toContain("Resume sending…");
    const member = org({ ...paused, may_resume: false });
    expect(member).not.toContain("Resume sending…");
    expect(member).toContain("Only an owner");
  });

  it("show consent, a pause and what was taken back, as text", () => {
    const html = panel({ paused: true, paused_by_you: true, revoked: ["voice"] });
    expect(html).toContain("Consent: email, SMS");
    expect(html).toContain("Consent taken back: voice calls");
    expect(html).toContain("Paused by you");
    expect(html).toContain("Resume this contact…");
    expect(html).toContain("&lt;b&gt;ana");
  });

  it("offer no way back from an opt-out", () => {
    expect(panel()).toContain("Opt out…");
    expect(panel({ opted_out: true })).not.toContain("<button");
  });

  it("offer an unknown sender the opt-out, and no pause", () => {
    const html = panel({ known: false, consents: [] });
    expect(html).toContain("Not a known contact");
    expect(html).toContain("Opt out…");
    expect(html).not.toContain("Pause this contact…");
  });
});
