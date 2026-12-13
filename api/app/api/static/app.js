"use strict";
// Everything from the server is shown with textContent: an email can hold any characters.

const EXAMPLES = [
  ["Quote for office cleaning", "Hi, could you send a quote for weekly cleaning of a 200 m2 office? You can reach me at +1 (415) 555-0134."],
  ["Cleaners did not show up", "Nobody came for our visit on Tuesday and nobody told us. This is the second time. What will you do about it?"],
  ["Question about invoice number 981", "We were billed twice this month. Can you check invoice number 981 and tell us when it is due?"],
];

const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function say(text) { $("message").textContent = text; }

async function call(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail;
    const text = typeof detail === "string" ? detail
      : detail && detail.error === "acknowledgement_required" ? "Tick every warning first."
      : detail && detail.error === "blocking_issues" ? "Correct the fields marked as blocking first."
      : "That did not work. Check what you typed.";
    const error = new Error(text);
    error.detail = detail;
    throw error;
  }
  return data;
}

async function act(button, work) {
  button.disabled = true;
  say("Working…");
  try {
    await work();
    say("");
  } catch (error) {
    say(error.message);
    alertNear(button, error.message);
  } finally {
    button.disabled = false;
  }
}

function alertNear(button, text) {
  const note = el("p", text, "notice");
  button.parentNode.appendChild(note);
  setTimeout(() => note.remove(), 8000);
}

function button(label, onClick) {
  const node = el("button", label);
  node.type = "button";
  node.addEventListener("click", () => act(node, onClick));
  return node;
}

function draftCard(email) {
  const card = el("article");
  card.append(el("h3", email.subject), el("blockquote", email.body));
  const draft = email.draft;
  if (!draft) {
    card.append(el("p", "No draft: " + (email.status === "needs_human" ? "the model's answer was not usable, so a person has to reply." : "the run did not finish."), "meta"));
    return card;
  }
  card.append(el("p", `Category: ${draft.category} · urgency: ${draft.urgency} · status: ${draft.status}`, "meta"));
  const open = draft.status === "pending";
  let body;
  if (open) {
    body = el("textarea");
    body.rows = 6;
    body.value = draft.body;
    body.setAttribute("aria-label", "Draft reply");
  } else {
    body = el("p", draft.body, "pre");
  }
  card.append(body);
  if (draft.cited_passages.length) {
    card.append(el("p", "Cited passages:", "meta"));
    for (const passage of draft.cited_passages) {
      card.append(el("blockquote", `${passage.source}\n${passage.text}`));
    }
  }
  // Warnings and reasons are separate lists: one warning can have several reasons.
  const reasons = el("div");
  const warnings = el("div");
  const boxes = new Map();
  const showWarnings = (flags, why) => {
    reasons.replaceChildren(...why.map((reason) => el("p", `Warning: ${reason}`, "meta")));
    for (const flag of flags) {
      if (!open || boxes.has(flag)) continue;
      const label = el("label");
      const box = el("input");
      box.type = "checkbox";
      boxes.set(flag, box);
      label.append(box, ` I checked: ${flag.replaceAll("_", " ")}`);
      warnings.append(label);
    }
  };
  showWarnings(draft.guardrail_flags, draft.guardrail_reasons);
  card.append(reasons, warnings);
  if (open) {
    const send = async (path, extra) => {
      await call(`/demo/drafts/${draft.id}/${path}`, { expected_version: draft.version, ...extra });
      await refresh();
    };
    const acks = () => [...boxes].filter(([, box]) => box.checked).map(([flag]) => flag);
    const approve = async () => {
      try {
        if (body.value === draft.body) await send("approve", { acknowledged_flags: acks() });
        else await send("edit", { body: body.value, acknowledged_flags: acks() });
      } catch (error) {
        // An edit can raise new warnings: show them so they can be ticked.
        if (error.detail && error.detail.error === "acknowledgement_required") {
          showWarnings(error.detail.flags, error.detail.reasons);
        }
        throw error;
      }
    };
    card.append(
      button("Approve", approve),
      button("Reject", () => send("reject", { reason: "Rejected in the demo" })),
    );
  }
  return card;
}

function extractionCard(x, started) {
  const card = el("article");
  card.append(el("h3", `${x.doc_type} · ${x.status}`));
  const table = el("table");
  const inputs = {};
  const open = started && x.status === "needs_review";
  for (const field of x.fields) {
    const row = el("tr");
    const cell = el("td");
    if (open) {
      const input = el("input");
      input.value = field.value || "";
      input.setAttribute("aria-label", field.name);
      inputs[field.name] = [input, field.value || ""];
      cell.append(input);
    } else {
      cell.textContent = field.value || "—";
    }
    row.append(el("th", field.name), cell, el("td", `confidence ${Math.round(field.confidence * 100)}%`));
    table.append(row);
  }
  card.append(table);
  for (const issue of x.issues) {
    card.append(el("p", `${issue.blocking ? "Blocking" : "Check"}: ${issue.field} — ${issue.problem}`, "meta"));
  }
  if (started) {
    const link = el("a", "Open the source file");
    link.href = `/demo/extractions/${x.id}/document`;
    card.append(el("p"), link);
  }
  if (open) {
    const send = async (path, extra) => {
      await call(`/demo/extractions/${x.id}/${path}`, { expected_version: x.version, ...extra });
      await refresh();
    };
    card.append(el("p"),
      button("Approve", () => {
        const changed = {};
        for (const [name, [input, before]] of Object.entries(inputs)) {
          if (input.value !== before) changed[name] = input.value || null;
        }
        return Object.keys(changed).length ? send("correct", { fields: changed }) : send("approve", {});
      }),
      button("Reject", () => send("reject", { reason: "Rejected in the demo" })),
    );
  }
  return card;
}

function auditTable(rows) {
  if (!rows.length) return el("p", "Nothing yet.", "meta");
  const table = el("table");
  const head = el("tr");
  head.append(el("th", "Time (UTC)"), el("th", "Who"), el("th", "Action"), el("th", "Model and tokens"));
  table.append(head);
  for (const row of rows) {
    const tr = el("tr");
    const model = [row.model, row.tokens === null ? "" : `${row.tokens} tokens`].filter(Boolean).join(", ");
    tr.append(el("td", row.at.slice(11, 19)), el("td", row.actor), el("td", row.action), el("td", model));
    table.append(tr);
  }
  return table;
}

function show(state) {
  $("hours").textContent = state.expires_hours;
  $("model").textContent = state.model;
  $("subject").maxLength = state.max_subject;
  $("body").maxLength = state.max_email;
  $("start").hidden = state.started;
  $("emails").replaceChildren(...(state.emails.length ? state.emails.map(draftCard) : [el("p", "Nothing yet.", "meta")]));
  $("extractions").replaceChildren(...state.extractions.map((x) => extractionCard(x, state.started)));
  $("audit").replaceChildren(auditTable(state.audit));
}

async function refresh() { show(await call("/demo/state")); }

for (const node of document.querySelectorAll("[data-example]")) {
  node.addEventListener("click", () => {
    const [subject, body] = EXAMPLES[Number(node.dataset.example)];
    $("subject").value = subject;
    $("body").value = body;
  });
}

$("email").addEventListener("submit", (event) => {
  event.preventDefault();
  act($("submit"), async () => {
    try {
      show(await call("/demo/emails", { subject: $("subject").value, body: $("body").value }));
    } catch (error) {
      await refresh();
      throw error;
    }
  });
});

$("start").addEventListener("click", () => act($("start"), async () => show(await call("/demo/start", {}))));

say("Loading… a free server can take a minute to wake up.");
refresh().then(() => say(""), (error) => say(error.message));
