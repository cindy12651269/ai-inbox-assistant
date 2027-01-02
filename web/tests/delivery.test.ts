import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import { sendAgain } from "@/app/(app)/extractions/[id]/actions";
import { DeliveryPanel } from "@/app/(app)/extractions/[id]/delivery";
import { attemptsText, deliveryText, outdatedText } from "@/lib/delivery";
import type { Delivery, ExtractionDetail } from "@/lib/types";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const DELIVERY = "1b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const failed: Delivery = {
  ...{ id: DELIVERY, version: 15, extraction_version: 2, state: "failed", attempts: 7 },
  ...{ last_attempt_at: "2027-01-02T10:00:00Z", next_attempt_at: null },
  ...{ http_status: 500, error_code: null, host: "receiver.example", may_send_again: true },
};
const extraction = (delivery: Delivery | null, version = 2) =>
  ({ id: ID, version, status: "approved", delivery }) as ExtractionDetail;
const html = (delivery: Delivery | null, version?: number) =>
  renderToStaticMarkup(
    createElement(DeliveryPanel, {
      extraction: extraction(delivery, version),
      onExtraction: () => {},
    }),
  );

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("sending again", () => {
  it("names the delivery and its version, once", async () => {
    callApi.mockResolvedValue({ ok: true, data: extraction(failed) });
    expect(await sendAgain(ID, DELIVERY, 15)).toMatchObject({ kind: "done" });
    expect(callApi).toHaveBeenCalledTimes(1);
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/extractions/${ID}/delivery/retry`);
    expect(JSON.parse(init.body)).toEqual({ delivery_id: DELIVERY, expected_version: 15 });
  });

  it.each([
    [403, "only an owner may", "Refused: only an owner may."],
    [409, "the delivery changed meanwhile", "Refused: the delivery changed meanwhile."],
    [503, undefined, "No clear answer: it may or may not have worked."],
  ])("reads the state again after a %i", async (status, detail, message) => {
    callApi.mockResolvedValueOnce({ ok: false, status, body: { detail } });
    callApi.mockResolvedValueOnce({ ok: true, data: extraction(failed) });
    const result = await sendAgain(ID, DELIVERY, 15);
    expect(result).toEqual({ kind: "problem", message, state: extraction(failed) });
    expect(callApi.mock.calls[1]).toEqual([`/extractions/${ID}`]);
  });

  it("says when the sign-in has ended, and calls nothing for an id that is not a UUID", async () => {
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await sendAgain(ID, DELIVERY, 15)).toEqual({ kind: "signed-out" });
    callApi.mockReset();
    expect(await sendAgain("../drafts", DELIVERY, 15)).toMatchObject({ kind: "problem" });
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("the words", () => {
  it.each([
    [{ state: "pending", attempts: 0 }, /^Waiting to be sent\. It leaves only while a worker/],
    [
      { state: "pending", attempts: 2, next_attempt_at: "2027-01-02T10:30:00Z" },
      /^Not delivered yet\. It is tried again after 2027-01-02 10:30 UTC\.$/,
    ],
    [{ state: "sending" }, /^Being sent now/],
    [{ state: "delivered" }, /^Delivered\.$/],
    [{ state: "failed" }, /^Not delivered: every attempt failed/],
    [{ state: "cancelled" }, /^Not sent: the extraction was changed first/],
  ] as [Partial<Delivery>, RegExp][])("for %o", (part, text) => {
    expect(deliveryText({ ...failed, ...part })).toMatch(text);
  });

  it("count the attempts and say what the last one gave", () => {
    expect(attemptsText(failed)).toBe("Attempts: 7 · last 2027-01-02 10:00 UTC (HTTP 500)");
    const timeout = { ...failed, http_status: null, error_code: "timeout" };
    expect(attemptsText(timeout)).toContain("(no answer within 10 seconds)");
    expect(attemptsText({ ...timeout, error_code: "unexpected" })).toContain("(unexpected)");
    const none = { ...failed, attempts: 0, last_attempt_at: null, http_status: null };
    expect(attemptsText(none)).toBe("Attempts: 0");
  });

  it("say that the receiver does not know of a reopening", () => {
    const delivered: Delivery = { ...failed, state: "delivered" };
    expect(outdatedText(delivered, { version: 2 })).toBeNull();
    expect(outdatedText(delivered, { version: 3 })).toMatch(/not told until it is approved/);
  });
});

describe("the panel", () => {
  it("is not there for an extraction that was never queued", () => {
    expect(html(null)).toBe("");
  });

  it("offers a failed delivery again to an owner, and has a line that is announced", () => {
    expect(html(failed)).toContain("Send again…");
    expect(html(failed)).toMatch(/role="status"/);
    expect(html({ ...failed, state: "delivered", may_send_again: false })).not.toContain("Send again");
  });

  it("says why it is not offered", () => {
    expect(html({ ...failed, may_send_again: false })).toContain("Only an owner can send it again");
    expect(html({ ...failed, may_send_again: false, host: null })).toContain("No webhook is set up");
  });
});
