import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));

import { uploadDocument } from "@/app/(app)/knowledge-base/actions";

function form(name = "refunds.md", content = "Refunds take 5 days.") {
  const data = new FormData();
  data.set("file", new File([content], name));
  return data;
}

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("uploadDocument", () => {
  it("sends the bytes as the body and the name in a header", async () => {
    const document = { id: "1", name: "refunds.md", outcome: "created", chunks: 1 };
    callApi.mockResolvedValue({ ok: true, data: document });
    expect(await uploadDocument(form())).toEqual({ kind: "done", document });
    const [path, init] = callApi.mock.calls[0];
    expect(path).toBe("/kb/documents");
    expect(init.method).toBe("POST");
    expect(init.headers["X-File-Name"]).toBe("refunds.md");
    expect(new TextDecoder().decode(init.body)).toBe("Refunds take 5 days.");
    expect(revalidatePath).toHaveBeenCalledWith("/knowledge-base");
  });

  it.each([
    [form("café.md"), "cannot be sent"],
    [form("退款.md"), "cannot be sent"],
    [form(" refunds.md"), "cannot be sent"],
    [form("big.txt", "a".repeat(200_001)), "larger than 200,000 bytes"],
    [new FormData(), "Choose a file"],
  ])("sends nothing it cannot send", async (data, message) => {
    const result = await uploadDocument(data);
    expect(result).toMatchObject({ kind: "problem", message: expect.stringContaining(message) });
    expect(callApi).not.toHaveBeenCalled();
  });

  it("sends a file of exactly the limit", async () => {
    callApi.mockResolvedValue({ ok: true, data: {} });
    await uploadDocument(form("full.txt", "a".repeat(200_000)));
    expect(callApi).toHaveBeenCalled();
  });

  it.each([403, 409, 413, 422, 502])("says what the API said with %i", async (status) => {
    callApi.mockResolvedValue({ ok: false, status, body: { detail: "the reason" } });
    expect(await uploadDocument(form())).toEqual({
      kind: "problem",
      message: "Refused: the reason.",
    });
    expect(revalidatePath).not.toHaveBeenCalled();
  });

  it("reports an ended sign-in", async () => {
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await uploadDocument(form())).toEqual({ kind: "signed-out" });
  });

  it.each([500, 502, 503])("does not claim anything after a bare %i", async (status) => {
    callApi.mockResolvedValue({ ok: false, status });
    expect(await uploadDocument(form())).toMatchObject({
      message: expect.stringContaining("could not be confirmed"),
    });
  });
});
