// What the panel holds and does. No DOM here: src/view.ts shows it. What a person types is kept in
// this object only, never in storage.
import { type Api, ApiError, type Decided, type Draft, type DraftRow, type Proposal, type ReadBy } from "./api.ts";
import { pictureFile } from "./screen.ts";
import { type Saved, type Session, SessionError } from "./session.ts";
import { boxText, oneLine } from "./text.ts";

/** The API's own limit (api/app/domain), so the box stops where it would refuse. */
export const MAX_BODY = 5000;
export const MAX_TITLE = 200;

/** From a picture to a task. The picture is here and nowhere else, and only until it was read. */
export type Capture =
  | { stage: "picture"; picture: string; readBy: ReadBy; stop: AbortController }
  /** `unsure`: no usable answer, so the task may exist already and is not asked for again. */
  | { stage: "task" | "unsure"; task: Proposal }
  | { stage: "created" };

export class Panel {
  screen: "sign-in" | "list" | "draft" = "sign-in";
  busy = false;
  notice = "";
  /** null: not read yet. */
  rows: DraftRow[] | null = null;
  next: string | null = null;
  draft: Draft | null = null;
  /** The reply as the person has it in the box. */
  text = "";
  /** Someone else changed the draft: show theirs beside the person's text. */
  conflict = false;
  readonly ticked = new Set<string>();
  /** Shown in front of the list or the draft, which stay as they are behind it. */
  capture: Capture | null = null;

  readonly #session: Session;
  readonly #api: Api;
  readonly #changed: () => void;
  /** Warnings the API found on an edited text, on top of those of the draft. */
  #found: { flags: string[]; reasons: string[] } | null = null;
  #user: string | null = null;
  #askedToDiscard = false;
  /** An answer that belongs to an earlier turn is dropped. */
  #turn = 0;

  constructor(session: Session, api: Api, changed: () => void) {
    this.#session = session;
    this.#api = api;
    this.#changed = changed;
  }

  get open(): boolean {
    return this.draft?.status === "pending";
  }
  get edited(): boolean {
    return this.draft !== null && this.text !== boxText(this.draft.body);
  }
  get flags(): string[] {
    return [...new Set([...(this.draft?.guardrail_flags ?? []), ...(this.#found?.flags ?? [])])];
  }
  get reasons(): string[] {
    return [...new Set([...(this.draft?.guardrail_reasons ?? []), ...(this.#found?.reasons ?? [])])];
  }
  get canApprove(): boolean {
    return this.open && !this.edited;
  }
  get canSave(): boolean {
    return this.open && this.edited && this.text.trim() !== "";
  }

  /** At the start, and when another window signs in or out. */
  async sessionIs(now: Saved | null): Promise<void> {
    if (now === null) {
      if (this.#user !== null) this.#reset("You are signed out.");
      this.#changed();
    } else if (now.kind === "ended") {
      this.#askToSignIn();
      this.#changed();
    } else if (now.user !== this.#user || (this.screen === "sign-in" && !this.busy)) {
      await this.#resume(now.user);
    }
  }

  async signIn(email: string, password: string): Promise<void> {
    const signedIn: Saved[] = [];
    await this.#run(
      () => this.#session.signIn(email, password),
      (now) => {
        signedIn.push(now);
      },
    );
    // Not if the news from the store was faster, or the person signed out again.
    for (const now of signedIn) await this.sessionIs(now);
  }

  async signOut(): Promise<void> {
    this.#reset("You are signed out.");
    this.#changed();
    await this.#session.signOut();
  }

  async list(): Promise<void> {
    if (this.busy) return;
    if (this.edited && !this.#askedToDiscard) {
      this.#askedToDiscard = true;
      this.#say("Your text is not saved. Press Back again to discard it.");
      return;
    }
    await this.#run(
      () => this.#api.pending(null),
      (page) => {
        this.#close();
        this.screen = "list";
        [this.rows, this.next] = [page.items, page.next_cursor];
      },
    );
  }

  async more(): Promise<void> {
    if (this.busy || this.next === null) return;
    const cursor = this.next;
    await this.#run(
      () => this.#api.pending(cursor),
      (page) => {
        this.rows = [...(this.rows ?? []), ...page.items];
        this.next = page.next_cursor;
        this.notice = `${this.rows.length} drafts shown.`;
      },
    );
  }

  async read(id: string): Promise<void> {
    if (this.busy) return;
    await this.#run(
      () => this.#api.draft(id),
      (draft) => {
        this.#close();
        this.screen = "draft";
        this.draft = draft;
        this.text = boxText(draft.body);
      },
    );
  }

  /** No redraw: the person is typing. */
  type(text: string): void {
    this.text = text;
    this.#askedToDiscard = false;
  }

  tick(flag: string, on: boolean): void {
    if (on) this.ticked.add(flag);
    else this.ticked.delete(flag);
  }

  approve(): Promise<void> {
    return this.#decide(this.canApprove, "Approved", (draft, flags) =>
      this.#api.approve(draft.id, draft.version, flags),
    );
  }

  save(): Promise<void> {
    const text = this.text;
    return this.#decide(this.canSave, "Edit saved and approved", (draft, flags) =>
      this.#api.edit(draft.id, draft.version, flags, text),
    );
  }

  /** The person pressed the shortcut. One picture at a time. */
  async takePicture(take: () => Promise<string>): Promise<void> {
    if (this.#user === null || this.screen === "sign-in") {
      this.#say("No picture was taken. Sign in first.");
      return;
    }
    if (this.capture !== null && this.capture.stage !== "created") {
      this.#say("No picture was taken. Finish what is open here first.");
      return;
    }
    if (this.busy) {
      this.#say("No picture was taken. The panel was busy: press the keys again.");
      return;
    }
    this.capture = null;
    await this.#run(
      async () => {
        const picture = await take().catch(() => null);
        if (picture === null) return "Chrome does not allow a picture of this page.";
        if (pictureFile(picture) === null) return "The picture is too large. Make the window smaller and try again.";
        const readBy = await this.#api.readBy();
        return readBy === null ? "The server has no model that reads pictures, so the picture was dropped." : { picture, readBy };
      },
      (taken) => {
        if (typeof taken === "string") this.notice = taken;
        else {
          this.capture = { stage: "picture", ...taken, stop: new AbortController() };
          this.notice = "Picture taken. It has not left the browser.";
        }
      },
      (error) => `${error.message} The picture was dropped.`,
    );
  }

  async summarize(): Promise<void> {
    const capture = this.capture;
    if (this.busy || capture?.stage !== "picture") return;
    const file = pictureFile(capture.picture);
    if (file === null) return;
    const asked = this.#run(
      () => this.#api.propose(file, capture.stop.signal),
      ({ title, urgency }) => {
        // Hidden characters become visible ones, which the person can delete.
        this.capture = { stage: "task", task: { title: oneLine(title).slice(0, MAX_TITLE), urgency } };
        this.notice = "Check the task. Nothing is created yet, and the picture is gone.";
      },
      (error) => `${error.message} No task was created. You can try again or discard the picture.`,
    );
    this.#say("The model is reading the picture. This can take a minute.");
    await asked;
  }

  /** At any moment but one: a task that is being created cannot be taken back. */
  discard(): void {
    const stage = this.capture?.stage;
    if (stage === undefined || (stage === "task" && this.busy)) return;
    this.#dropCapture();
    this.#turn++;
    this.busy = false;
    this.#say(stage === "picture" || stage === "task" ? "Discarded. No task was created." : "");
  }

  async createTask(): Promise<void> {
    const capture = this.capture;
    if (this.busy || capture?.stage !== "task" || capture.task.title.trim() === "") return;
    await this.#run(
      () => this.#api.createTask(capture.task),
      () => {
        this.capture = { stage: "created" };
        this.notice = "Task created.";
      },
      (error) => {
        if (error.status >= 400 && error.status < 500) return `${error.message} No task was created.`;
        this.capture = { stage: "unsure", task: capture.task };
        return "No usable answer from the API, so the task may or may not have been created.";
      },
    );
  }

  #dropCapture(): void {
    if (this.capture?.stage === "picture") this.capture.stop.abort();
    this.capture = null;
  }

  async #decide(
    allowed: boolean,
    past: string,
    ask: (draft: Draft, flags: string[]) => Promise<Decided>,
  ): Promise<void> {
    const draft = this.draft;
    if (this.busy || !allowed || draft === null) return;
    const flags = this.flags.filter((flag) => this.ticked.has(flag));
    await this.#run(
      async () => {
        const result = await ask(draft, flags);
        return result.kind === "conflict" ? { ...result, current: await this.#current(draft.id) } : result;
      },
      (result) => {
        if (result.kind === "done") {
          this.#close();
          this.draft = result.draft;
          this.text = boxText(result.draft.body);
          this.notice = result.changed ? `${past}. Nothing has been sent.` : "This had already been done. Nothing has been sent.";
        } else if (result.kind === "flags") {
          this.#found = result;
          this.notice = "Tick every warning, then try again. Nothing was saved.";
        } else if (result.kind === "refused") {
          this.notice = `Refused: ${result.detail}.`;
        } else if (result.current === null) {
          this.notice = "This draft changed meanwhile and could not be read again. Nothing was saved; your text is still here.";
        } else {
          this.#replace(result.current);
        }
      },
    );
  }

  /** Someone else was faster. The warnings are those of another text now, so the ticks go. */
  #replace(current: Draft): void {
    const edited = this.edited;
    this.draft = current;
    this.#found = null;
    this.ticked.clear();
    this.conflict = edited;
    if (!edited) this.text = boxText(current.body);
    this.notice = edited
      ? "Someone changed this draft meanwhile, so nothing was saved. Your text is kept; compare it with the current draft."
      : "Someone changed this draft meanwhile, so nothing was saved. This is the current draft.";
  }

  async #current(id: string): Promise<Draft | null> {
    try {
      return await this.#api.draft(id);
    } catch (error) {
      if (error instanceof SessionError && error.reason !== "unavailable") throw error;
      return null;
    }
  }

  /** Signed in. The work of the same person goes on; nobody sees another person's. */
  async #resume(user: string): Promise<void> {
    if (this.#user !== user) this.#reset("");
    this.#user = user;
    const kept = this.draft;
    this.screen = kept === null ? "list" : "draft";
    if (kept === null) return this.list();
    await this.#run(
      () => this.#api.draft(kept.id),
      (current) => {
        if (current.version !== kept.version || current.status !== kept.status) this.#replace(current);
      },
    );
  }

  #askToSignIn(): void {
    this.#turn++;
    this.#dropCapture();
    this.busy = false;
    this.screen = "sign-in";
    this.notice = `Your sign-in has ended. Sign in again.${this.edited ? " Your text is kept." : ""}`;
  }

  #close(): void {
    this.draft = null;
    this.text = "";
    this.conflict = false;
    this.#found = null;
    this.#askedToDiscard = false;
    this.ticked.clear();
  }

  #reset(notice: string): void {
    this.#turn++;
    this.#dropCapture();
    this.#close();
    this.#user = null;
    this.busy = false;
    this.screen = "sign-in";
    this.rows = null;
    this.next = null;
    this.notice = notice;
  }

  #say(notice: string): void {
    this.notice = notice;
    this.#changed();
  }

  /** `failed`: what to say of an error of the API, if not the usual. */
  async #run<T>(ask: () => Promise<T>, show: (answer: T) => void, failed?: (error: ApiError) => string): Promise<void> {
    const turn = ++this.#turn;
    this.busy = true;
    this.#say("");
    try {
      const answer = await ask();
      if (turn !== this.#turn) return;
      show(answer);
    } catch (error) {
      if (turn !== this.#turn) return;
      if (failed && error instanceof ApiError) this.notice = failed(error);
      else this.#fail(error);
    }
    this.busy = false;
    this.#changed();
  }

  #fail(error: unknown): void {
    if (error instanceof SessionError && error.reason === "ended") this.#askToSignIn();
    else if (error instanceof SessionError && error.reason === "signed-out") this.#reset(error.message);
    else if (error instanceof ApiError && error.status === 0 && this.draft !== null) {
      this.notice = "No usable answer from the API, so this may or may not have been saved. Your text is still here, and trying again is safe.";
    } else if (error instanceof SessionError || error instanceof ApiError) this.notice = error.message;
    else this.notice = "Something went wrong in the panel. Close it and open it again.";
  }
}
