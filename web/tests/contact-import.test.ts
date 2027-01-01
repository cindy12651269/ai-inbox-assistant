import { beforeEach, describe, expect, it, vi } from "vitest";

const { callApi } = vi.hoisted(() => ({ callApi: vi.fn() }));
vi.mock("@/lib/api", () => ({ callApi, problemMessage: (status: number) => `problem ${status}` }));

import { previewImport, readColumns, runImport } from "@/app/(app)/contacts/actions";
import {
  choiceProblem,
  columnName,
  consentChanges,
  errorText,
  STATEMENT,
  warnings,
} from "@/lib/contact-import";
import type { ImportCounts } from "@/lib/types";

const DIGEST = "d".repeat(64);

function form(content = "email\nana@example.com") {
  const data = new FormData();
  data.set("file", new File([content], "Ana Silva +14155550101.csv"));
  data.append("column", "email:0");
  data.append("column", "name:1");
  data.set("timezone", "Asia/Taipei");
  data.set("digest", DIGEST);
  data.set("confirmed", STATEMENT.version);
  return data;
}

beforeEach(() => callApi.mockReset());

describe("the calls", () => {
  it("sends the choices in the query, and the digest and the file's name in neither", async () => {
    callApi.mockResolvedValue({ ok: true, data: {} });
    await readColumns(form());
    await previewImport(form());
    await runImport(form());
    const choices = "?timezone=Asia%2FTaipei&column=email%3A0&column=name%3A1";
    expect(callApi.mock.calls.map(([path]) => path)).toEqual([
      "/contacts/import/columns",
      `/contacts/import/preview${choices}`,
      `/contacts/import${choices}&confirmed=import-v1`,
    ]);
    const inits = callApi.mock.calls.map(([, init]) => init);
    expect(inits.map((init) => init.headers["X-Import-Digest"])).toEqual([
      undefined,
      undefined,
      DIGEST,
    ]);
    expect(JSON.stringify(callApi.mock.calls)).not.toContain("Silva");
    expect(new TextDecoder().decode(inits[2].body)).toBe("email\nana@example.com");
  });

  it("sends no file over the limit, and none that is missing", async () => {
    expect(await readColumns(form("a".repeat(500_001)))).toMatchObject({
      message: "The file is larger than 500,000 bytes.",
    });
    expect(await runImport(new FormData())).toMatchObject({ message: "Choose a file first." });
    expect(callApi).not.toHaveBeenCalled();
  });

  it("says what the API said", async () => {
    const detail = { reason: "not_utf8", message: "the file is not UTF-8 text" };
    callApi.mockResolvedValue({ ok: false, status: 422, body: { detail } });
    expect(await readColumns(form())).toEqual({
      kind: "problem",
      message: "Refused: the file is not UTF-8 text.",
    });
  });

  it("tells a changed result and an ended sign-in apart", async () => {
    const detail = { reason: "changed", message: "m" };
    callApi.mockResolvedValue({ ok: false, status: 409, body: { detail } });
    expect(await runImport(form())).toEqual({ kind: "changed" });
    callApi.mockResolvedValue({ ok: false, status: 401 });
    expect(await runImport(form())).toEqual({ kind: "signed-out" });
  });

  it.each([500, 502, 503])("does not claim anything after a bare %i", async (status) => {
    callApi.mockResolvedValue({ ok: false, status });
    expect(await runImport(form())).toMatchObject({
      message: expect.stringContaining("could not be confirmed"),
    });
  });
});

describe("the words", () => {
  const none: ImportCounts = {
    ...{ new: 0, updated: 0, unchanged: 0, invalid: 0, invalid_asking_to_stop: 0 },
    ...{ gain_consent: 0, gain_consent_existing: 0, lose_consent: 0, lose_consent_new_phone: 0 },
    ...{ newly_opted_out: 0, kept_opted_out: 0, yes_ignored: 0, yes_revoked: 0 },
  };

  it("always says who gains and loses consent, even when it is nobody", () => {
    expect(consentChanges(none)).toEqual(["0 contacts gain consent.", "0 contacts lose consent."]);
    expect(warnings(none)).toEqual([]);
    const [gain, lose] = consentChanges({
      ...none,
      ...{ gain_consent: 3, gain_consent_existing: 2, lose_consent: 1, lose_consent_new_phone: 1 },
    });
    expect(gain).toContain("3 contacts gain consent, 2 of them already in your contacts.");
    expect(lose).toBe(
      "1 contact loses consent (1 because the phone number is a different one).",
    );
  });

  it("says that an opt-out beats a yes, and that errors can hide a no", () => {
    const [ignored, hidden] = warnings({ ...none, yes_ignored: 1, invalid_asking_to_stop: 2 });
    expect(ignored).toContain("The opt-out wins");
    expect(hidden).toContain("Rows with errors that hold a “no” or an opt-out: 2.");
  });

  it("says that a consent taken back stays taken back, and what was never recorded", () => {
    expect(warnings({ ...none, yes_revoked: 2 })).toEqual([
      "Rows that say yes for a channel the contact took back before: 2. It stays taken back; a file cannot give it again.",
    ]);
    const [gain] = consentChanges({ ...none, gain_consent: 1, gain_consent_existing: 1 });
    expect(gain).toContain("before January 2027 was not recorded");
  });

  it("names a column by its place too", () => {
    expect(columnName(["Email", ""], 0)).toBe("Column 1 (Email)");
    expect(columnName(["Email", ""], 1)).toBe("Column 2");
  });

  it("suggests a time zone only when the API does", () => {
    const error = { row: 2, column: 1, reason: "bad_timezone", asks_to_stop: false };
    expect(errorText({ ...error, suggestion: "Asia/Taipei" })).toContain("Did you mean Asia/Taipei?");
    expect(errorText({ ...error, suggestion: null })).not.toContain("Did you mean");
    expect(errorText({ ...error, reason: "made_up", suggestion: null })).toBe("Cannot be read.");
  });

  it("refuses choices the API would refuse", () => {
    const columns = ["Email", "Name"];
    expect(choiceProblem({ name: 1 }, "UTC", columns)).toContain("email address");
    expect(choiceProblem({ email: 0, name: 0 }, "UTC", columns)).toContain("Column 1 (Email)");
    expect(choiceProblem({ email: 0 }, "", columns)).toContain("time zone");
    expect(choiceProblem({ email: 0, name: 1 }, "UTC", columns)).toBeNull();
  });
});
