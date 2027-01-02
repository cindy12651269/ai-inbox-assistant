import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import { CrmPanel } from "@/app/(app)/drafts/[id]/crm";
import { tryCrmAgain } from "@/app/(app)/drafts/[id]/crm-actions";
import { crmAttempts, crmText } from "@/lib/crm";
import type { CrmSync, DraftDetail } from "@/lib/types";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const failed: CrmSync = {
  ...{ version: 15, state: "failed", attempts: 7, set_up: true, may_try_again: true },
  ...{ last_attempt_at: "2027-01-02T10:00:00Z", next_attempt_at: null },
  ...{ http_status: 500, error_code: null },
};
const draft = (crm: CrmSync | null) => ({ id: ID, version: 2, status: "approved", crm }) as DraftDetail;
const html = (crm: CrmSync | null) =>
  renderToStaticMarkup(createElement(CrmPanel, { draft: draft(crm), onDraft: () => {} }));

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("trying again", () => {
  it("names the sync's version, once", async () => {
    callApi.mockResolvedValue({ ok: true, data: draft(failed) });
    expect(await tryCrmAgain(ID, 15)).toMatchObject({ kind: "done" });
    expect(callApi).toHaveBeenCalledTimes(1);
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/drafts/${ID}/crm/retry`);
    expect(JSON.parse(init.body)).toEqual({ expected_version: 15 });
  });

  it.each([
    [403, "only an owner may", "Refused: only an owner may."],
    [409, "the CRM sync changed meanwhile", "Refused: the CRM sync changed meanwhile."],
    [503, undefined, "No clear answer: it may or may not have worked."],
  ])("reads the state again after a %i", async (status, detail, message) => {
    callApi.mockResolvedValueOnce({ ok: false, status, body: { detail } });
    callApi.mockResolvedValueOnce({ ok: true, data: draft(failed) });
    expect(await tryCrmAgain(ID, 15)).toEqual({ kind: "problem", message, state: draft(failed) });
    expect(callApi.mock.calls[1]).toEqual([`/drafts/${ID}`]);
  });

  it("says when the sign-in has ended, and calls nothing for an id that is not a UUID", async () => {
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await tryCrmAgain(ID, 15)).toEqual({ kind: "signed-out" });
    callApi.mockReset();
    expect(await tryCrmAgain("../me", 15)).toMatchObject({ kind: "problem" });
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("the words", () => {
  it.each([
    [{ state: "pending", attempts: 0 }, /^Waiting to be synced\. It happens only while a worker/],
    [
      { state: "pending", attempts: 2, next_attempt_at: "2027-01-02T10:30:00Z" },
      /^Not synced yet\. It is tried again after 2027-01-02 10:30 UTC\.$/,
    ],
    [{ state: "syncing" }, /^Being synced now/],
    [{ state: "synced" }, /^Synced: the contact, the approval/],
    [{ state: "failed" }, /^Not synced: every attempt failed/],
    [{ state: "skipped", error_code: "automated_address" }, /automatic address, not a person\.$/],
    [{ state: "skipped", error_code: "no_address" }, /no usable email address\.$/],
  ] as [Partial<CrmSync>, RegExp][])("for %o", (part, text) => {
    expect(crmText({ ...failed, ...part })).toMatch(text);
    expect(crmText({ ...failed, ...part })).not.toMatch(/\bsent\b/i);
  });

  it("count the attempts and say what the last one gave", () => {
    expect(crmAttempts(failed)).toBe("Attempts: 7 · last 2027-01-02 10:00 UTC (HTTP 500)");
    const timeout = { ...failed, http_status: null, error_code: "timeout" };
    expect(crmAttempts(timeout)).toContain("(no answer within 10 seconds)");
    expect(crmAttempts({ ...timeout, error_code: "unexpected" })).toContain("(unexpected)");
    const skipped: CrmSync = {
      ...{ ...timeout, state: "skipped", attempts: 0 },
      ...{ last_attempt_at: null, error_code: "no_address" },
    };
    expect(crmAttempts(skipped)).toBe("Attempts: 0");
  });
});

describe("the panel", () => {
  it("is not there for a draft that was never queued", () => {
    expect(html(null)).toBe("");
  });

  it("offers a failed sync again to an owner, and has a line that is announced", () => {
    expect(html(failed)).toContain("Try again…");
    expect(html(failed)).toMatch(/role="status"/);
    expect(html({ ...failed, state: "synced", may_try_again: false })).not.toContain("Try again");
  });

  it("says why it is not offered", () => {
    expect(html({ ...failed, may_try_again: false })).toContain("Only an owner can try it again");
    expect(html({ ...failed, may_try_again: false, set_up: false })).toContain("No CRM is set up now");
  });
});
