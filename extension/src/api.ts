// The only way to the data: seven calls to the FastAPI backend, as the signed-in person.
import { PRIVATE, type Session, SessionError } from "./session.ts";

const TIMEOUT_MS = 30_000;
/** Longer than the API waits for its model (MAX_WAIT_S in api/app/ocr/screen.py). */
const MODEL_TIMEOUT_MS = 110_000;

export interface DraftRow {
  id: string;
  subject: string;
  category: string;
  urgency: string;
  guardrail_flags: string[];
}

export interface Draft {
  id: string;
  status: string;
  version: number;
  body: string;
  original_body: string;
  category: string;
  urgency: string;
  guardrail_flags: string[];
  guardrail_reasons: string[];
  cited_passages: { source: string | null; text: string | null }[];
  reply_subject: string;
  message: { sender: string; subject: string; body: string; received_at: string };
}

export type Decided =
  | { kind: "done"; changed: boolean; draft: Draft }
  | { kind: "flags"; flags: string[]; reasons: string[] }
  | { kind: "conflict" }
  | { kind: "refused"; detail: string };

/** Who would see a picture: a model on the API's own computer, or somebody's service. */
export type ReadBy = { kind: "own" } | { kind: "outside"; name: string };

export const URGENCIES = ["low", "normal", "high", "urgent"] as const;
export type Urgency = (typeof URGENCIES)[number];
export interface Proposal {
  title: string;
  urgency: Urgency;
}

/** What the person is told. Fixed texts: nothing from an answer, a token or an address. */
export class ApiError extends Error {
  /** 0: no answer, so what was asked may or may not have been done. */
  readonly status: number;

  constructor(status: number, says: Record<number, string> = {}) {
    super(says[status] ?? SAYS[status] ?? "The API could not answer. Try again later.");
    this.status = status;
  }
}

const SAYS: Record<number, string> = {
  0: "The API cannot be reached.",
  403: "This account belongs to no organization, or may not do this.",
  404: "Not found in your organization.",
  422: "The API refused the input.",
};

const SAYS_OF_PICTURE: Record<number, string> = {
  413: "The picture is too large.",
  422: "The API cannot read this picture.",
  502: "The model gave no usable answer.",
  503: "The model cannot be reached.",
  504: "The model took too long.",
};

export class Api {
  readonly #base: string;
  readonly #session: Session;

  constructor(base: string, session: Session) {
    this.#base = base;
    this.#session = session;
  }

  /** Oldest first, as the API gives them. */
  async pending(cursor: string | null): Promise<{ items: DraftRow[]; next_cursor: string | null }> {
    const params = new URLSearchParams({ status: "pending", ...(cursor !== null && { cursor }) });
    const { status, answer } = await this.#call("GET", `/drafts?${params.toString()}`);
    if (status !== 200) throw new ApiError(status);
    const page = answer as { items?: unknown; next_cursor?: unknown } | null;
    if (!Array.isArray(page?.items) || !page.items.every(isRow)) throw new ApiError(500);
    return { items: page.items, next_cursor: typeof page.next_cursor === "string" ? page.next_cursor : null };
  }

  async draft(id: string): Promise<Draft> {
    const { status, answer } = await this.#call("GET", `/drafts/${encodeURIComponent(id)}`);
    if (status !== 200) throw new ApiError(status);
    if (!isDraft(answer)) throw new ApiError(500);
    return answer;
  }

  /** The endpoints the web app uses, with the version that was shown. `via` is for the audit row
   * only, and neither endpoint sends. */
  approve(id: string, version: number, flags: string[]): Promise<Decided> {
    return this.#decide(id, "approve", { expected_version: version, acknowledged_flags: flags });
  }

  edit(id: string, version: number, flags: string[], body: string): Promise<Decided> {
    return this.#decide(id, "edit", { expected_version: version, acknowledged_flags: flags, body });
  }

  /** null: the API has no model that reads pictures. */
  async readBy(): Promise<ReadBy | null> {
    const { status, answer } = await this.#call("GET", "/screen-summary");
    if (status !== 200 || !isObject(answer)) throw new ApiError(status === 200 ? 500 : status);
    const by = answer["read_by"];
    if (by === null) return null;
    if (isObject(by) && by["kind"] === "own") return { kind: "own" };
    if (isObject(by) && by["kind"] === "outside" && typeof by["name"] === "string") {
      return { kind: "outside", name: by["name"] };
    }
    throw new ApiError(500);
  }

  /** Sends the picture, once. The API keeps nothing of it and creates nothing. */
  async propose(picture: Blob, stop: AbortSignal): Promise<Proposal> {
    const { status, answer } = await this.#call("POST", "/screen-summary", picture, stop);
    if (status !== 200) throw new ApiError(status, SAYS_OF_PICTURE);
    if (!isProposal(answer)) throw new ApiError(502, SAYS_OF_PICTURE);
    return { title: answer.title, urgency: answer.urgency };
  }

  /** The endpoint for every task that a person adds. */
  async createTask(task: Proposal): Promise<void> {
    const { status } = await this.#call("POST", "/tasks", { kind: "todo", title: task.title, urgency: task.urgency });
    if (status !== 201) throw new ApiError(status);
  }

  async #decide(id: string, action: "approve" | "edit", body: object): Promise<Decided> {
    const path = `/drafts/${encodeURIComponent(id)}/${action}`;
    const { status, answer } = await this.#call("POST", path, { ...body, via: "extension" });
    if (status === 200) {
      const done = answer as { changed?: unknown; draft?: unknown } | null;
      // It was done, but cannot be shown: the person is told to look again, as for no answer.
      if (!isDraft(done?.draft)) throw new ApiError(0);
      return { kind: "done", changed: done.changed === true, draft: done.draft };
    }
    if (status === 409) return { kind: "conflict" };
    if (status === 422) {
      const detail = (answer as { detail?: unknown } | null)?.detail;
      if (typeof detail === "string") return { kind: "refused", detail };
      const needed = detail as { error?: unknown; flags?: unknown; reasons?: unknown } | null | undefined;
      if (needed?.error === "acknowledgement_required" && isTexts(needed.flags)) {
        return { kind: "flags", flags: needed.flags, reasons: isTexts(needed.reasons) ? needed.reasons : [] };
      }
    }
    throw new ApiError(status);
  }

  async #call(method: "GET" | "POST", path: string, body?: object, stop?: AbortSignal): Promise<{ status: number; answer: unknown }> {
    let token = await this.#session.token();
    let result = await this.#send(token, method, path, body, stop);
    // A 401 comes before anything is done, so asking once more with a new token is safe.
    if (result.status === 401) {
      token = await this.#session.token(token);
      result = await this.#send(token, method, path, body, stop);
    }
    if (result.status === 401) {
      await this.#session.end(token);
      throw new SessionError("ended");
    }
    return result;
  }

  async #send(token: string, method: string, path: string, body?: object, stop?: AbortSignal) {
    const picture = body instanceof Blob;
    const late = AbortSignal.timeout(picture ? MODEL_TIMEOUT_MS : TIMEOUT_MS);
    try {
      const response = await fetch(this.#base + path, {
        method,
        headers: { authorization: `Bearer ${token}`, ...(body && { "content-type": picture ? "image/png" : "application/json" }) },
        ...(body && { body: picture ? body : JSON.stringify(body) }),
        ...PRIVATE,
        signal: stop ? AbortSignal.any([late, stop]) : late,
      });
      return { status: response.status, answer: (await response.json().catch(() => null)) as unknown };
    } catch {
      throw new ApiError(0);
    }
  }
}

type Fields = Record<string, unknown>;
const isObject = (value: unknown): value is Fields => typeof value === "object" && value !== null;
const isTexts = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === "string");
const hasTexts = (value: Fields, ...names: string[]) => names.every((name) => typeof value[name] === "string");
const isTextOrNull = (value: unknown) => value === null || typeof value === "string";

const isRow = (value: unknown): value is DraftRow =>
  isObject(value) && hasTexts(value, "id", "subject", "category", "urgency") && isTexts(value["guardrail_flags"]);

const isProposal = (value: unknown): value is Proposal =>
  isObject(value) && hasTexts(value, "title") && URGENCIES.some((urgency) => urgency === value["urgency"]);

const isDraft = (value: unknown): value is Draft =>
  isObject(value) &&
  hasTexts(value, "id", "status", "body", "original_body", "category", "urgency", "reply_subject") &&
  Number.isInteger(value["version"]) &&
  isTexts(value["guardrail_flags"]) &&
  isTexts(value["guardrail_reasons"]) &&
  Array.isArray(value["cited_passages"]) &&
  value["cited_passages"].every((p) => isObject(p) && isTextOrNull(p["source"]) && isTextOrNull(p["text"])) &&
  isObject(value["message"]) &&
  hasTexts(value["message"], "sender", "subject", "body", "received_at");
