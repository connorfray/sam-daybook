// views/task.js: task detail, route #/task/<id> (CONTRACTS 13).
//
// GET /api/tasks/<id> -> {task, block, updates}. Shows the task's rendered text, the task it is a subtask
// of (a link), status, due, waiting on, opened and closed dates, categories, and its updates grouped by day (newest first, each with
// Jump to day), plus the Radar's actions: Mark done or Reopen, Update, Due date, Waiting on, Drop,
// Open record, Jump to note. Reloads on tasks-changed and day-saved; a reload that fails (no answer, or a server error)
// keeps the task on screen, and only an answer that the task is gone (404) replaces it.

import { h, fmt, plural, debounce } from "../util.js";
import { icon, chip, catChip, dueChip, waitChip, emptyState } from "../ui.js";
import { on, catById, personById, resolvePerson } from "../state.js";
import { get } from "../api.js";
import { renderInline } from "../tokens.js";
import { setTaskStatus, editDue, editWaiting, addUpdate, openRecord, blockHref } from "../radar.js";

const enc = encodeURIComponent;
const STATUS_LABELS = { open: "Open", done: "Done", dropped: "Dropped" };

/** Rendered body (chips, links, formatting) from tokens.js; plain text if rendering fails. */
function rendered(body) {
  try {
    return renderInline(body || "");
  } catch (err) {
    console.error("Could not render the text", err);
    return document.createTextNode(String(body || ""));
  }
}

function muted(text) {
  return h("span", { class: "muted", text });
}

function field(label, ...value) {
  return [h("dt", { text: label }), h("dd", {}, ...value)];
}

function statusIcon(status) {
  if (status === "done") return icon("square-check", { size: 15, label: "Done", cls: "entry-status" });
  if (status === "dropped") return icon("x", { size: 15, label: "Dropped", cls: "entry-status" });
  return icon("square", { size: 15, label: "Open", cls: "entry-status" });
}

function entryEl(entry) {
  const b = entry.block || {};
  const body = h("div", { class: ["entry-body", b.kind === "heading" && `is-heading level-${b.level || 1}`, b.kind === "task" && "is-task"] });
  if (b.kind === "task" && b.task) body.append(statusIcon(b.task.status));
  const text = rendered(b.body);
  if (String(text.textContent || "").trim()) body.append(text);
  else body.append(muted("Empty update"));
  if (b.eff_private) body.append(h("span", { class: "entry-private", title: "Private" }, icon("lock", { size: 12, label: "Private" })));
  const li = h("li", { class: "entry" }, body);
  if (entry.children && entry.children.length) li.append(h("ul", { class: "entry-list" }, entry.children.map(entryEl)));
  return li;
}

export async function mount(el, params = {}) {
  const id = String(params.id || "");
  const page = h("div", { class: "page task-page" });
  el.append(page);
  let detail = null;
  let seq = 0;
  let gone = false;

  const reload = debounce(() => load(), 250);
  const offs = [
    on("tasks-changed", () => reload()),
    on("day-saved", () => reload()),
    on("categories-changed", () => render()),
    on("people-changed", () => render()),
  ];

  async function load() {
    reload.cancel();
    const my = ++seq;
    try {
      const r = await get(`/api/tasks/${enc(id)}`);
      if (my !== seq || gone) return;
      detail = r;
      render();
    } catch (err) {
      if (my !== seq || gone) return;
      const missing = Boolean(err && err.status === 404);
      // The task on screen stays when a reload fails; the next tasks-changed or day-saved loads it again.
      if (detail && !missing) return;
      detail = null;
      page.replaceChildren(h(
        "div",
        { class: "view-placeholder" },
        emptyState(missing ? "This task was not found." : "This task could not load."),
        h("p", {}, h("a", { href: "#/today", text: "Go to Today" })),
      ));
    }
  }

  function actionButton(iconName, label, onClick, opts = {}) {
    return h("button", {
      type: "button",
      class: ["btn", "small", opts.danger && "danger"],
      title: opts.title || null,
      disabled: Boolean(opts.disabled),
      dataset: { fk: opts.fk || label },
      onClick,
    }, icon(iconName, { size: 14 }), label);
  }

  function render() {
    if (!detail || gone) return;
    const { task, block } = detail;
    const updates = detail.updates || [];
    const status = task.status || "open";
    const open = status === "open";
    const hasCats = (task.categories || []).some((cid) => catById(cid));

    const check = h("input", {
      type: "checkbox",
      class: "task-check",
      checked: status === "done",
      "aria-label": open ? "Mark done" : "Reopen",
      dataset: { fk: "check" },
    });
    // A dropped task shows a mixed box (like the note's) and the box reopens it, as its label says.
    check.indeterminate = status === "dropped";
    check.addEventListener("change", () => setTaskStatus(task, status === "dropped" || !check.checked ? "open" : "done"));

    const head = h(
      "header",
      { class: "task-head" },
      check,
      h("h1", { class: ["task-title", !open && `is-${status}`] }, rendered(block ? block.body : task.body)),
    );

    const actions = h(
      "div",
      { class: "toolbar task-actions", role: "group", "aria-label": "Task actions" },
      actionButton("message-square-plus", "Add update", () => addUpdate(task), { title: "Add a note on this task to today's note" }),
      actionButton("calendar", "Due date", (e) => editDue(task, e.currentTarget)),
      actionButton("user", "Waiting on", (e) => editWaiting(task, e.currentTarget)),
      // Drop and Reopen share one focus key: after the page redraws, focus stays on the button that swapped.
      open
        ? actionButton("circle-x", "Drop", () => setTaskStatus(task, "dropped"), { danger: true, fk: "status" })
        : actionButton("rotate-ccw", "Reopen", () => setTaskStatus(task, "open"), { fk: "status" }),
      actionButton("book-open", "Open record", (e) => openRecord(task, e.currentTarget), { disabled: !hasCats }),
      h("a", { class: "btn small ghost", href: blockHref(task) }, icon("corner-down-right", { size: 14 }), "Jump to note"),
    );

    const statusParts = [h("span", { class: ["task-status", `is-${status}`], text: STATUS_LABELS[status] || status })];
    if (task.eff_private) statusParts.push(chip("Private", { kind: "private", icon: "lock" }));

    let waiting = [muted("Not waiting on anyone")];
    if (task.waiting_name) {
      const person = (task.waiting_on != null && personById(task.waiting_on)) || resolvePerson(task.waiting_name);
      waiting = [waitChip(task.waiting_name, { href: person ? `#/person/${person.id}` : undefined })];
      if (task.waiting_since) waiting.push(muted(`since ${fmt.date(task.waiting_since)}`));
    }

    const age = Number(task.age_days) || 0;
    const opened = [
      h("a", { href: blockHref(task), text: fmt.date(task.opened_on), "aria-label": `Opened ${fmt.date(task.opened_on)}, jump to the note` }),
      muted(age ? `${plural(age, "day")} ago` : "today"),
    ];

    const cats = (task.categories || []).map((cid) => catById(cid)).filter(Boolean);
    // A subtask: the task it sits under in its note (the Radar shows the same link as "in: <text>").
    const parent = task.parent_task && task.parent_task.id ? task.parent_task : null;
    const fields = h(
      "dl",
      { class: "task-fields" },
      parent
        ? field("Subtask of", h("a", { class: "task-parent", href: `#/task/${enc(parent.id)}`, text: parent.text || "Untitled task" }))
        : null,
      field("Status", ...statusParts),
      field("Due", task.due ? dueChip(task.due, { status }) : muted("No due date")),
      field("Waiting on", ...waiting),
      field("Opened", ...opened),
      task.closed_on ? field(status === "dropped" ? "Dropped" : "Closed", h("span", { text: fmt.date(task.closed_on) })) : null,
      field("Categories", ...(cats.length ? cats.map((c) => catChip(c, { href: `#/category/${c.id}` })) : [muted("No category")])),
    );

    const total = updates.reduce((n, g) => n + ((g.entries && g.entries.length) || 0), 0);
    const section = h(
      "section",
      { class: "section task-updates", "aria-labelledby": "task-updates-title" },
      h("h2", { class: "section-title", id: "task-updates-title" }, "Updates", h("span", { class: "badge", text: String(total) })),
    );
    if (!updates.length) {
      section.append(emptyState("No updates yet. Add update puts a note on this task in today's note."));
    }
    for (const g of updates) {
      const first = g.entries && g.entries[0] && g.entries[0].block ? g.entries[0].block.id : null;
      section.append(h(
        "div",
        { class: "task-update-day" },
        h(
          "div",
          { class: "task-update-head" },
          h("h3", { class: "task-update-date", text: fmt.weekdayDate(g.day) }),
          h("a", {
            class: "task-jump",
            href: first ? `#/day/${g.day}?focus=${enc(first)}` : `#/day/${g.day}`,
            text: "Jump to day",
            "aria-label": `Jump to day, ${fmt.date(g.day)}`,   // the shown words first (WCAG 2.5.3)
          }),
        ),
        h("ul", { class: "entry-list" }, (g.entries || []).map(entryEl)),
      ));
    }

    const focused = document.activeElement && page.contains(document.activeElement)
      ? document.activeElement.closest(".task-actions button, .task-check") : null;
    const focusKey = focused ? focused.dataset.fk : null;
    page.replaceChildren(h("p", { class: "task-eyebrow", text: "Task" }), head, actions, fields, section);
    if (focusKey) {
      const again = Array.from(page.querySelectorAll(".task-actions button, .task-check")).find((b) => b.dataset.fk === focusKey);
      if (again && !again.disabled) again.focus({ preventScroll: true });
    }
  }

  await load();
  return {
    unmount() {
      gone = true;
      for (const off of offs) off();
      reload.cancel();
    },
  };
}
