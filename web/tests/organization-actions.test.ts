import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi, revalidatePath } = vi.hoisted(() => ({
  callApi: vi.fn(),
  revalidatePath: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));
vi.mock("next/cache", () => ({ revalidatePath }));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect:${to}`);
  },
}));

import { createOrganization } from "@/app/(app)/organization/actions";

function create(name: string) {
  const data = new FormData();
  data.set("name", name);
  return createOrganization({ name: "", message: "" }, data);
}

beforeEach(() => {
  callApi.mockReset();
  revalidatePath.mockReset();
});

describe("createOrganization", () => {
  it("sends the name only and goes to the inbox", async () => {
    callApi.mockResolvedValue({ ok: true, data: {} });
    await expect(create("  Riverside  ")).rejects.toThrow("redirect:/");
    const [path, init] = callApi.mock.calls[0];
    expect([path, init.method, init.body]).toEqual(["/orgs", "POST", '{"name":"Riverside"}']);
    expect(revalidatePath).toHaveBeenCalledWith("/", "layout");
  });

  it("goes to the inbox of an organization they have already", async () => {
    callApi.mockResolvedValue({ ok: false, status: 409 });
    await expect(create("Riverside")).rejects.toThrow("redirect:/");
  });

  it.each([
    [422, { detail: "the name has no visible character" }, "Refused: the name has no visible"],
    [422, { detail: [{ msg: "x" }] }, "problem 422"],
    [503, undefined, "problem 503"],
  ])("keeps the name and explains a %i", async (status, body, message) => {
    callApi.mockResolvedValue({ ok: false, status, body });
    const state = await create("Riverside");
    expect(state).toMatchObject({ name: "Riverside", message: expect.stringContaining(message) });
  });

  it("sends nothing without a name", async () => {
    expect((await create("   ")).message).toContain("Enter a name");
    expect(callApi).not.toHaveBeenCalled();
  });
});
