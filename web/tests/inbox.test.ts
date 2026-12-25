import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { read } = vi.hoisted(() => ({ read: vi.fn() }));
vi.mock("@/lib/api", () => ({ read }));

import MessagePage from "@/app/(app)/messages/[id]/page";
import InboxPage from "@/app/(app)/page";
import { formatTime, isUuid } from "@/lib/format";

const ID = "0b4f1c1e-7d0a-4b2f-9a51-0c6f4f1e2a3b";
const inbox = async (query: { cursor?: string } = {}) =>
  renderToStaticMarkup(await InboxPage({ searchParams: Promise.resolve(query) }));
const detail = async (id: string) =>
  renderToStaticMarkup(await MessagePage({ params: Promise.resolve({ id }) }));
const message = {
  id: ID,
  sender: "ana@example.com",
  subject: "<img src=x onerror=alert(1)>",
  body: '<a href="https://evil.example.com">click</a>',
  received_at: "2026-11-02T09:00:00Z",
  triage_status: "drafted",
  draft: null,
  draft_id: null,
  has_attachments: false,
  attachments: [],
};

beforeEach(() => read.mockReset());

describe("inbox", () => {
  it("passes the cursor on and links to the next page", async () => {
    read.mockResolvedValue({ ok: true, data: { items: [message], next_cursor: "a+b/=" } });
    const html = await inbox({ cursor: "x&limit=1" });
    expect(read).toHaveBeenCalledWith("/messages?cursor=x%26limit%3D1");
    expect(html).toContain('href="/?cursor=a%2Bb%2F%3D"');
    expect(html).toContain(`href="/messages/${ID}"`);
  });

  it("shows a problem instead of a list", async () => {
    read.mockResolvedValue({ ok: false, message: "Try again." });
    expect(await inbox()).toContain('role="alert"');
  });
});

describe("message", () => {
  it("shows outside text as text, with no link or element made from it", async () => {
    read.mockResolvedValue({ ok: true, data: message });
    const html = await detail(ID);
    expect(html).not.toContain("<img");
    expect(html).not.toContain('href="https://evil');
    expect(html).toContain("&lt;img src=x");
  });

  it.each(["../drafts", "1", `${ID}/send`])("asks the API nothing for %s", async (id) => {
    expect(await detail(id)).toContain("Not found.");
    expect(read).not.toHaveBeenCalled();
  });
});

describe("format", () => {
  it("shows times in UTC and accepts only UUIDs", () => {
    expect(formatTime("2026-11-02T10:30:00+01:00")).toBe("2026-11-02 09:30 UTC");
    expect(formatTime("soon")).toBe("soon");
    expect(isUuid(ID)).toBe(true);
  });
});
