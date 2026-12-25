import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import { decide, type Decision } from "@/app/(app)/drafts/[id]/actions";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const edit: Decision = { kind: "edit", version: 2, flags: ["amount"], body: "Hello\nthere" };
const refused = (status: number, detail?: unknown) => ({
  ok: false,
  status,
  body: detail === undefined ? undefined : { detail },
});

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("decide", () => {
  it.each([
    [{ kind: "approve", version: 1, flags: [] }, "approve", { acknowledged_flags: [] }],
    [edit, "edit", { acknowledged_flags: ["amount"], body: "Hello\nthere" }],
    [{ kind: "reject", version: 1, reason: "no" }, "reject", { reason: "no" }],
  ] as [Decision, string, object][])("sends %o to /%s, never to send", async (d, path, rest) => {
    callApi.mockResolvedValue({ ok: true, data: { changed: true, draft: { id: ID } } });
    expect(await decide(ID, d)).toMatchObject({ kind: "done", changed: true });
    const [url, init] = callApi.mock.calls[0];
    expect(url).toBe(`/drafts/${ID}/${path}`);
    expect(JSON.parse(init.body)).toEqual({ expected_version: d.version, ...rest });
    expect(revalidatePath).toHaveBeenCalled();
  });

  it("reads the current draft after a version conflict", async () => {
    callApi.mockResolvedValueOnce(refused(409, "draft changed"));
    callApi.mockResolvedValueOnce({ ok: true, data: { version: 3 } });
    expect(await decide(ID, edit)).toEqual({ kind: "conflict", current: { version: 3 } });
    expect(callApi.mock.calls[1]).toEqual([`/drafts/${ID}`]);
  });

  it("asks for the flags the API found", async () => {
    const detail = { error: "acknowledgement_required", flags: ["amount"], reasons: ["a sum"] };
    callApi.mockResolvedValue(refused(422, detail));
    expect(await decide(ID, edit)).toEqual({
      kind: "flags",
      flags: ["amount"],
      reasons: ["a sum"],
    });
  });

  it.each([
    [refused(401), { kind: "signed-out" }],
    [refused(403), { kind: "problem", message: "problem 403" }],
    [refused(503), { kind: "problem", message: "problem 503" }],
    [refused(422, "the body is empty"), { kind: "problem", message: "Refused: the body is empty." }],
    [refused(422, [{ msg: "x" }]), { kind: "problem", message: "problem 422" }],
  ])("answers %o", async (answer, expected) => {
    callApi.mockResolvedValue(answer);
    expect(await decide(ID, edit)).toEqual(expected);
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it.each([
    ["../kb", edit],
    [ID, { kind: "send", version: 1 } as unknown as Decision],
  ])("calls nothing for %s %o", async (id, decision) => {
    expect((await decide(id, decision)).kind).toBe("problem");
    expect(callApi).not.toHaveBeenCalled();
  });
});
