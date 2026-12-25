import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, requestApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  requestApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({
  callApi,
  requestApi,
  problemMessage: (status: number) => `problem ${status}`,
}));
vi.mock("next/cache", () => ({ revalidatePath }));

import { review, type ExtractionDecision } from "@/app/(app)/extractions/[id]/actions";
import { GET } from "@/app/(app)/extractions/[id]/document/route";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const approve: ExtractionDecision = { kind: "approve", version: 1 };
const refused = (status: number, detail?: unknown) => ({
  ok: false,
  status,
  body: detail === undefined ? undefined : { detail },
});

beforeEach(() => {
  callApi.mockReset();
  requestApi.mockReset();
  revalidatePath.mockReset();
});

describe("review", () => {
  it.each([
    [approve, "approve", {}],
    [{ kind: "reopen", version: 2 }, "reopen", {}],
    [{ kind: "reject", version: 1, reason: "no" }, "reject", { reason: "no" }],
    [
      { kind: "correct", version: 3, fields: { total: "5.00" }, docType: null },
      "correct",
      { fields: { total: "5.00" }, doc_type: null },
    ],
  ] as [ExtractionDecision, string, object][])("sends %o to /%s", async (d, path, rest) => {
    callApi.mockResolvedValue({ ok: true, data: { changed: true, extraction: { id: ID } } });
    expect(await review(ID, d)).toMatchObject({ kind: "done", changed: true });
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/extractions/${ID}/${path}`);
    expect(JSON.parse(init.body)).toEqual({ expected_version: d.version, ...rest });
    expect(revalidatePath).toHaveBeenCalled();
  });

  it("reads the current extraction after a version conflict", async () => {
    callApi.mockResolvedValueOnce(refused(409, "changed"));
    callApi.mockResolvedValueOnce({ ok: true, data: { version: 3 } });
    expect(await review(ID, approve)).toEqual({ kind: "conflict", current: { version: 3 } });
    expect(callApi.mock.calls[1]).toEqual([`/extractions/${ID}`]);
  });

  it("returns the blocking issues", async () => {
    const issues = [{ field: "total", problem: "not_a_number", blocking: true }];
    callApi.mockResolvedValue(refused(422, { error: "blocking_issues", issues }));
    expect(await review(ID, approve)).toEqual({ kind: "blocked", issues });
  });

  it.each([
    [refused(401), { kind: "signed-out" }],
    [refused(403), { kind: "problem", message: "problem 403" }],
    [refused(404), { kind: "problem", message: "problem 404" }],
    [refused(422, "nothing was changed"), { kind: "problem", message: "Refused: nothing was changed." }],
  ])("maps %o", async (answer, expected) => {
    callApi.mockResolvedValue(answer);
    expect(await review(ID, approve)).toEqual(expected);
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("calls nothing for an id that is not a UUID", async () => {
    expect(await review("../drafts", approve)).toMatchObject({ kind: "problem" });
    expect(callApi).not.toHaveBeenCalled();
  });
});

describe("the download route", () => {
  const get = (id = ID) => GET(new Request("http://web/"), { params: Promise.resolve({ id }) });
  const file = (headers: Record<string, string>) =>
    new Response("%PDF-", {
      headers: { "Content-Type": "application/pdf", "Set-Cookie": "a=b", ...headers },
    });

  it("passes the file on as an attachment that is not stored", async () => {
    requestApi.mockResolvedValue(file({ "Content-Disposition": 'attachment; filename="d.pdf"' }));
    const response = await get();
    expect(requestApi).toHaveBeenCalledWith(`/extractions/${ID}/document`);
    expect(await response.text()).toBe("%PDF-");
    expect(response.headers.get("content-disposition")).toBe('attachment; filename="d.pdf"');
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("set-cookie")).toBeNull();
  });

  it("refuses a file that would be shown instead of saved", async () => {
    requestApi.mockResolvedValue(file({}));
    expect((await get()).status).toBe(502);
  });

  it("sends an ended sign-in to sign-in and back", async () => {
    requestApi.mockResolvedValue(401);
    const response = await get();
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(
      `/sign-in?next=${encodeURIComponent(`/extractions/${ID}`)}`,
    );
  });

  it.each([403, 404, 413, 503])("answers %i as text", async (status) => {
    requestApi.mockResolvedValue(new Response("{}", { status }));
    const response = await get();
    expect(response.status).toBe(status);
    expect(response.headers.get("content-type")).toContain("text/plain");
  });

  it("calls nothing for an id that is not a UUID", async () => {
    expect((await get("x")).status).toBe(404);
    expect(requestApi).not.toHaveBeenCalled();
  });
});
