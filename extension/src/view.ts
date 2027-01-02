// Shows the panel. Every text becomes a text node through `h`, with hidden characters made visible;
// there is no HTML from a string anywhere.
import { type Draft, type Proposal, type ReadBy, URGENCIES } from "./api.ts";
import { type Capture, MAX_BODY, MAX_TITLE, type Panel } from "./model.ts";
import { oneLine, visible, words } from "./text.ts";

const URGENT = ["high", "urgent"];

type Props = Record<string, string | boolean>;

function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Props = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value !== false) element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.map((child) => (typeof child === "string" ? visible(child) : child)));
  return element;
}

function button(id: string, label: string, act: () => unknown, props: Props = {}): HTMLButtonElement {
  const element = h("button", { id, type: "button", ...props }, label);
  element.addEventListener("click", () => void act());
  return element;
}

export class View {
  readonly #panel: Panel;
  readonly #webUrl: string;
  readonly #main: HTMLElement;
  readonly #notice: HTMLElement;
  #shown = "";
  /** The keys that take a picture, or "". */
  shortcut = "";

  constructor(panel: Panel, webUrl: string, main: HTMLElement, notice: HTMLElement) {
    this.#panel = panel;
    this.#webUrl = webUrl;
    this.#main = main;
    this.#notice = notice;
  }

  render(): void {
    const panel = this.#panel;
    const place = `${panel.capture?.stage ?? ""} ${panel.screen} ${panel.screen === "draft" ? (panel.draft?.id ?? "") : ""}`;
    const moved = place !== this.#shown;
    this.#shown = place;
    const focused = this.#main.contains(document.activeElement) ? document.activeElement?.id : undefined;

    this.#main.setAttribute("aria-busy", String(panel.busy));
    this.#main.replaceChildren(
      ...(panel.screen === "sign-in" ? this.#signIn() : panel.capture ? this.#capture(panel.capture) : panel.screen === "list" ? this.#list() : this.#draft()),
    );
    // Stays in the page, so that a screen reader announces each new text.
    this.#notice.textContent = visible(panel.notice);

    // The page is rebuilt, so the keyboard's place is put back; on a new screen it is the heading.
    const same = focused ? document.getElementById(focused) : null;
    if (moved) this.#main.querySelector("h1")?.focus();
    else if (same !== null && !same.matches(":disabled")) same.focus();
    else if (focused !== undefined) (panel.notice ? this.#notice : this.#main.querySelector("h1"))?.focus();
  }

  #signIn(): Node[] {
    const email = h("input", { id: "email", type: "email", autocomplete: "username", required: true });
    const password = h("input", { id: "password", type: "password", autocomplete: "current-password", required: true });
    const form = h(
      "form",
      {},
      h("label", { for: "email" }, "Email"),
      email,
      h("label", { for: "password" }, "Password"),
      password,
      h("button", { id: "sign-in", type: "submit" }, this.#panel.busy ? "Signing in…" : "Sign in"),
    );
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (this.#panel.busy) return;
      const typed = [email.value, password.value] as const;
      void this.#panel.signIn(...typed);
      // The form was rebuilt without the password; the address is not secret to the person.
      const again = document.getElementById("email");
      if (again instanceof HTMLInputElement) again.value = typed[0];
    });
    return [
      h("h1", { tabindex: "-1" }, "Sign in"),
      form,
      h("p", { class: "quiet" }, "With the same account as in the web app. Closing the browser signs you out."),
    ];
  }

  #top(...left: Node[]): Node {
    const out = button("sign-out", "Sign out", () => this.#panel.signOut(), { class: "plain" });
    return h("nav", { "aria-label": "Panel" }, ...left, out);
  }

  #list(): Node[] {
    const { rows, next, busy } = this.#panel;
    const items = (rows ?? []).map((row) => {
      const open = button(`open-${row.id}`, "", () => this.#panel.read(row.id), { class: "row" });
      const flags = row.guardrail_flags.length;
      open.append(
        h("span", { class: "subject" }, oneLine(row.subject) || "(no subject)"),
        h("span", { class: URGENT.includes(row.urgency) ? "urgent" : "quiet" }, `Urgency: ${words(row.urgency)}`),
        h("span", { class: "quiet" }, ` · ${words(row.category)}${flags ? ` · ${flags} to check` : ""}`),
      );
      return h("li", {}, open);
    });
    return [
      this.#top(button("refresh", "Refresh", () => this.#panel.list(), { class: "plain" })),
      h("h1", { tabindex: "-1" }, "Pending drafts"),
      items.length ? h("ul", { class: "rows" }, ...items) : h("p", {}, busy ? "Loading…" : rows === null ? "The drafts could not be read." : "No draft is waiting."),
      ...(next === null ? [] : [button("more", "Show more", () => this.#panel.more())]),
      h("h2", {}, "Make a task from a page"),
      h(
        "p",
        { id: "how" },
        this.shortcut === ""
          ? "No keys are set for this. Choose them at chrome://extensions/shortcuts, then open the panel again."
          : `Press ${this.shortcut} on the page beside this panel. You see the picture before anything is sent.`,
      ),
    ];
  }

  #capture(capture: Capture): Node[] {
    if (capture.stage === "picture") return this.#picture(capture.picture, capture.readBy);
    if (capture.stage === "task") return this.#task(capture.task);
    const unsure = capture.stage === "unsure";
    return [
      h("h1", { tabindex: "-1" }, unsure ? "Was the task created?" : "Task created"),
      ...(unsure
        ? [h("p", {}, "Look for it in the web app before you make it again:"), h("p", { class: "box", id: "unsure" }, oneLine(capture.task.title))]
        : []),
      h("p", {}, h("a", { id: "tasks", href: `${this.#webUrl}/tasks`, target: "_blank", rel: "noopener noreferrer" }, "Open the tasks in the web app")),
      button("close", "Close", () => {
        this.#panel.discard();
      }),
    ];
  }

  #picture(picture: string, readBy: ReadBy): Node[] {
    const { busy } = this.#panel;
    return [
      h("h1", { tabindex: "-1" }, "Picture of the page"),
      h("img", { id: "picture", src: picture, alt: "The picture that was taken" }),
      h(
        "p",
        { id: "reader" },
        ...(readBy.kind === "own"
          ? ["A model on the API server's own computer will read it. It is sent to no outside service."]
          : ["It will be sent to an outside service: ", h("strong", {}, oneLine(readBy.name)), "."]),
      ),
      h("p", { class: "quiet" }, "Discard it if it shows something that the model must not see. This extension and the API do not keep it."),
      h(
        "div",
        { class: "actions" },
        button("summarize", busy ? "Reading…" : "Summarize", () => this.#panel.summarize()),
        this.#discard(),
      ),
    ];
  }

  #task(task: Proposal): Node[] {
    const { busy } = this.#panel;
    const title = h("input", { id: "title", type: "text", maxlength: String(MAX_TITLE), autocomplete: "off", readonly: busy });
    title.value = task.title;
    const urgency = h("select", { id: "urgency", disabled: busy }, ...URGENCIES.map((value) => h("option", { value }, words(value))));
    urgency.value = task.urgency;
    const create = button("create", busy ? "Creating…" : "Create task", () => this.#panel.createTask());
    create.disabled = task.title.trim() === "";
    title.addEventListener("input", () => {
      task.title = title.value;
      create.disabled = task.title.trim() === "";
    });
    urgency.addEventListener("change", () => {
      task.urgency = URGENCIES.find((value) => value === urgency.value) ?? task.urgency;
    });
    return [
      h("h1", { tabindex: "-1" }, "New task"),
      h("p", {}, "A model wrote this from the picture, and it can be wrong."),
      h("label", { for: "title" }, "Title"),
      title,
      h("label", { for: "urgency" }, "Urgency"),
      urgency,
      h("p", { class: "quiet" }, "Only the title and the urgency are saved. The picture and the address of the page are not. Email addresses, phone numbers and the like are masked."),
      h("div", { class: "actions" }, create, this.#discard()),
    ];
  }

  #discard(): Node {
    return button(
      "discard",
      "Discard",
      () => {
        this.#panel.discard();
      },
      { class: "plain" },
    );
  }

  #draft(): Node[] {
    const panel = this.#panel;
    const draft = panel.draft;
    if (draft === null) return [];
    return [
      this.#top(button("back", "Back", () => panel.list(), { class: "plain" })),
      h("h1", { tabindex: "-1" }, oneLine(draft.reply_subject) || "(no subject)"),
      h("p", { class: "to" }, `To: ${oneLine(draft.message.sender)}`),
      h("p", {}, h("strong", {}, `Draft ${words(draft.status)}`), ` · urgency: ${words(draft.urgency)} · ${words(draft.category)}`),
      h("h2", {}, "The email"),
      h("p", { class: "quiet" }, `${oneLine(draft.message.subject)} · ${time(draft.message.received_at)}`),
      h("p", { class: "box", id: "email-body" }, draft.message.body),
      ...this.#warnings(),
      ...this.#reply(draft),
      ...passages(draft),
    ];
  }

  #warnings(): Node[] {
    const panel = this.#panel;
    if (panel.flags.length === 0) return [];
    const boxes = panel.flags.map((flag, index) => {
      if (!panel.open) return h("p", {}, words(flag)); // decided: nothing to tick any more
      const box = h("input", { id: `flag-${index}`, type: "checkbox" });
      box.checked = panel.ticked.has(flag);
      box.addEventListener("change", () => {
        panel.tick(flag, box.checked);
      });
      return h("label", { class: "tick" }, box, `I have checked: ${words(flag)}`);
    });
    return [
      h(
        "fieldset",
        {},
        h("legend", {}, "Warnings"),
        ...(panel.reasons.length ? [h("ul", {}, ...panel.reasons.map((reason) => h("li", {}, reason)))] : []),
        ...boxes,
      ),
    ];
  }

  #reply(draft: Draft): Node[] {
    const panel = this.#panel;
    const link = h(
      "a",
      { id: "web", href: `${this.#webUrl}/drafts/${encodeURIComponent(draft.id)}`, target: "_blank", rel: "noopener noreferrer" },
      "Open this draft in the web app",
    );
    const parts: Node[] = [];
    if (panel.conflict) parts.push(h("h2", {}, "Current draft"), h("p", { class: "box", id: "current" }, draft.body));
    if (draft.original_body !== draft.body) {
      parts.push(h("details", {}, h("summary", {}, "Original AI draft"), h("p", { class: "box" }, draft.original_body)));
    }
    if (!panel.open && !panel.edited) {
      parts.push(h("h2", {}, "Reply"), h("p", { class: "box", id: "reply-text" }, draft.body));
      return [...parts, h("p", {}, "The panel never sends. To send or cancel: "), link];
    }

    const box = h("textarea", { id: "reply", rows: "8", maxlength: String(MAX_BODY), readonly: !panel.open || panel.busy });
    box.value = panel.text;
    // A text box cannot mark what it does not show, so a text with such characters is shown twice.
    const hidden = h("div", { id: "hidden", role: "status" });
    const approve = button("approve", "Approve as it is", () => panel.approve());
    const save = button("save", "Save edit and approve", () => panel.save());
    const refresh = () => {
      approve.disabled = !panel.canApprove;
      save.disabled = !panel.canSave;
      const shown = visible(panel.text);
      hidden.replaceChildren(
        ...(shown === panel.text
          ? []
          : [h("p", { class: "urgent" }, "This reply holds characters that cannot be seen. Here they are marked:"), h("p", { class: "box" }, shown)]),
      );
    };
    box.addEventListener("input", () => {
      panel.type(box.value);
      refresh();
    });
    refresh();
    parts.push(h("h2", {}, h("label", { for: "reply" }, panel.open ? "Reply" : "Your text (not saved)")), box, hidden);
    if (panel.open) {
      parts.push(
        h("div", { class: "actions" }, approve, save),
        h("p", { class: "quiet" }, "Approving does not send. To send, reject or cancel: "),
      );
    }
    return [...parts, link];
  }
}

function passages(draft: Draft): Node[] {
  const items = draft.cited_passages.map((passage) =>
    h("li", { class: "box" }, h("strong", {}, oneLine(passage.source ?? "Unknown source")), `\n${passage.text ?? ""}`),
  );
  return [h("h2", {}, "Cited passages"), items.length ? h("ul", { class: "rows" }, ...items) : h("p", { class: "quiet" }, "None.")];
}

function time(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? oneLine(iso) : `${at.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
