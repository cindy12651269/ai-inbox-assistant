import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import {
  cancelSend,
  reconcileDraft,
  resolveDraft,
  sendDraft,
} from "@/app/(app)/drafts/[id]/send-actions";
import { holdText, MAY_LEAVE_LATER, outcomeText, queuedText, workerText } from "@/lib/send-words";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const draft = { id: ID, status: "sending" };
const out = (outcome: string) => ({ outcome, reason: "why", retry_at: null, draft });
const writes = () => callApi.mock.calls.filter(([, init]) => init?.method === "POST");

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("send, reconcile and resolve", () => {
  it.each([
    [() => sendDraft(ID, 2), "send", { expected_version: 2 }],
    [() => cancelSend(ID, "request-1"), "cancel-send", { request_id: "request-1" }],
    [() => reconcileDraft(ID), "reconcile", undefined],
    [
      () => resolveDraft(ID, 3, "not_sent"),
      "resolve-send",
      { expected_version: 3, outcome: "not_sent" },
    ],
  ])("call the API once", async (call, path, body) => {
    callApi.mockResolvedValue({ ok: true, data: out("sent") });
    expect(await call()).toMatchObject({ kind: "outcome", outcome: "sent", draft });
    expect(callApi).toHaveBeenCalledTimes(1);
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/drafts/${ID}/${path}`);
    expect(init.body && JSON.parse(init.body)).toEqual(body);
  });

  it.each([
    [202, "queued"],
    [409, "blocked"],
    [409, "paused"],
    [502, "send_failed"],
    [502, "send_unknown"],
  ])("read the outcome of a %i (%s)", async (status, outcome) => {
    callApi.mockResolvedValue(
      status < 300 ? { ok: true, data: out(outcome) } : { ok: false, status, body: out(outcome) },
    );
    expect(await sendDraft(ID, 1)).toMatchObject({ kind: "outcome", outcome });
    expect(callApi).toHaveBeenCalledTimes(1);
  });

  it("tell a conflict from a blocked send, and show what the server holds", async () => {
    callApi.mockResolvedValueOnce({ ok: false, status: 409, body: { detail: "draft changed" } });
    callApi.mockResolvedValueOnce({ ok: true, data: draft });
    expect(await sendDraft(ID, 1)).toEqual({
      kind: "refused",
      message: "Refused: draft changed.",
      current: draft,
    });
    expect(writes()).toHaveLength(1);
  });

  it.each([500, 502, 503])("say it is uncertain on a %i with no outcome", async (status) => {
    callApi.mockResolvedValue({ ok: false, status });
    expect(await sendDraft(ID, 1)).toEqual({ kind: "uncertain", current: null });
    expect(writes()).toHaveLength(1); // never sent again
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("report an ended sign-in", async () => {
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await sendDraft(ID, 1)).toEqual({ kind: "signed-out" });
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("call nothing for an id that is not a UUID", async () => {
    expect((await sendDraft("x/../y", 1)).kind).toBe("refused");
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("outcome words", () => {
  it("never suggest sending again when it is unknown", () => {
    expect(outcomeText("send", "send_unknown", "TimeoutError", null, false)).not.toContain("again");
  });

  it("say why and until when", () => {
    const text = outcomeText("send", "queued", "quiet_hours", "2026-12-26T08:00:00Z", false);
    expect(text).toContain("quiet hours");
    expect(text).toContain("2026-12-26 08:00 UTC");
  });

  it("say before the confirmation that the reply may leave later", () => {
    expect(MAY_LEAVE_LATER).toContain("leaves later without asking you again");
  });

  it("never promise that a queued reply will leave", () => {
    const at = { request_id: "r", due_at: "2026-12-26T08:00:00Z", expires_at: "2026-12-27T08:00:00Z" };
    const queued = queuedText({ ...at, state: "queued" });
    expect(queued).toContain("Queued, will be sent after 2026-12-26 08:00 UTC, if the contact");
    expect(queued).toContain("by 2026-12-27 08:00 UTC, it is not sent");
    expect(queuedText({ ...at, state: "overdue" })).toContain("it was due after");
    expect(queuedText({ ...at, state: "expired" })).toMatch(/^Not sent/);

    // An opt-out is not a pause.
    const held = queuedText({ ...at, state: "overdue" }, "org_paused");
    expect(held).toContain("held back while the pause lasts");
    expect(held).toContain("by 2026-12-27 08:00 UTC, it is not sent");
    expect(queuedText({ ...at, state: "expired" }, "org_paused")).toMatch(/^Not sent/);
    expect(queuedText({ ...at, state: "overdue" }, "opted_out")).toContain("it was due after");
  });

  it("say whether a send worker is running, and since when none was seen", () => {
    expect(workerText({ running: true, seen_at: "2026-12-26T08:00:00Z" })).toBe(
      "A send worker is running.",
    );
    expect(workerText({ running: false, seen_at: "2026-12-26T08:00:00Z" })).toContain(
      "No send worker has been seen since 2026-12-26 08:00 UTC.",
    );
    expect(workerText({ running: false, seen_at: null })).toContain("has ever been seen");
  });

  it("say why a reply cannot leave, before and after the press", () => {
    expect(holdText("contact_paused")).toBe("This reply cannot leave now: this contact is paused.");
    expect(holdText("no_consent:email")).toContain("has not agreed to email");
    expect(outcomeText("send", "paused", "org_paused", null, true)).toBe(
      "Nothing was sent or queued: sending is paused for the whole organization.",
    );
  });
});
