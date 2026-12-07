// views/record.js: one category's record page (#/category/<id>), SPEC 7.3, 8.2, and 9.
//
// Header: name, kind, aliases, folder path with Open folder and Open notes file, sync status
// and a sync switch, plus the paused banner (Open file, Overwrite with app version, Stop
// syncing this vendor). The composer "Add a note to <name>" appends a tagged top-level bullet
// to today's note. Sections: Key dates (matched feed rows with source and as-of; Make task;
// link and unlink rows; only while a renewals tracker or contract matrix is set up), Open tasks,
// Timeline (read-only, grouped by day, newest first, Jump to day), Closed tasks (collapsed),
// People linked to the vendor.
//
// The page helpers shared with person.js, search.js, library.js, and the other pages also
// live here: task rows, read-only outlines, search snippets, jump to a block, short dates,
// and switches. tokens.js and autocomplete.js (fe-editor) load dynamically, so a missing or
// broken module degrades to plain text and a composer without autocomplete.

import { h, fmt, plural, parseIso, daysBetween, localTodayIso, debounce, copyText } from "../util.js";
import {
  icon, iconButton, chip, catChip, dueChip, waitChip, dot, syncLabel, menu, popover, toast, modal, confirm, emptyState,
} from "../ui.js";
import {
  state, on, emit, catById, resolveCategory, resolvePerson, personById, refreshCategories, refreshSync, sourceSetUp,
} from "../state.js";
import { get, post, patch } from "../api.js";
import { navigate, isMissingModuleError } from "../router.js";

let tokens = null;
try {
  tokens = await import("../tokens.js");
} catch (err) {
  if (!isMissingModuleError(err)) console.error("tokens.js could not load; notes show as plain text", err);
}

// ---------------------------------------------------------------------------
// Shared helpers (exported for the other pages)
// ---------------------------------------------------------------------------

const PREFIX_RE = /^(?:\[[ xX-]\][ \t]|#{1,3}[ \t]+)/;
const CATEGORY_RE = /(?<![A-Za-z0-9_@.])@(?:\[([^\[\]\n]{1,120})\]|([A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?))/g;
const WORD_NAME_RE = /^[A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?$/;
const WAIT_TOKEN_RE = /(?<![A-Za-z0-9_])[Ww][Aa][Ii][Tt]:(?:\[[^\[\]\n]{1,120}\]|[A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?)/g;
const DUE_TOKEN_RE = /(?<![A-Za-z0-9_])[Dd][Uu][Ee]:\d{4}-\d{2}-\d{2}(?=$|[\s\[\].,;:!?)])/g;
// Link a row with nothing typed and no rows at all: no renewal rows are loaded
const NO_FEED_ROWS = "No tracker rows are loaded. Set up a renewals tracker in Settings, Renewal dates.";

export function todayIso() {
  return state.today || localTodayIso();
}

/** "Nov 8" for this year, "Jun 30, 2027" for any other year. */
export function shortDate(iso) {
  if (!parseIso(iso)) return "";
  return String(iso).slice(0, 4) === todayIso().slice(0, 4) ? fmt.monthDay(iso) : fmt.date(iso);
}

/** "today", "tomorrow", "yesterday", "in 5 days", "3 days ago". */
export function relDays(iso) {
  const n = daysBetween(todayIso(), iso);
  if (!Number.isFinite(n)) return "";
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  if (n === -1) return "yesterday";
  return n > 0 ? `in ${n} days` : `${-n} days ago`;
}

/** Time for a timestamp: "3:31 PM" today, else "Nov 2, 2026, 5:02 PM". */
export function stamp(ts) {
  if (!ts) return "";
  return String(ts).slice(0, 10) === todayIso() ? fmt.time(ts) : fmt.dateTime(ts);
}

export function fileName(path) {
  return String(path || "").split(/[\\/]/).filter(Boolean).pop() || "";
}

export function badge(text, cls) {
  return h("span", { class: ["badge", cls], text });
}

/** Run render(), then put focus back on the element with the same data-fk inside container. */
export function keepFocus(container, render) {
  const active = document.activeElement;
  const key = active && container.contains(active) && active.dataset ? active.dataset.fk : null;
  render();
  if (!key) return;
  const next = container.querySelector(`[data-fk="${CSS.escape(key)}"]`);
  if (next && typeof next.focus === "function") next.focus({ preventScroll: true });
}

/** Section heading row: title, optional count, optional actions on the right. */
export function sectionHead(title, count, ...actions) {
  return h(
    "div",
    { class: "pg-section-head" },
    h("h2", { class: "section-title" }, title, count == null ? null : h("span", { class: "badge pg-count", text: String(count) })),
    actions.length ? h("div", { class: "pg-section-actions" }, ...actions) : null,
  );
}

/** Page header: title, optional subtitle node(s), actions on the right. */
export function pageHeader(title, subtitle, ...actions) {
  return h(
    "header",
    { class: "page-header" },
    h("div", { class: "pg-titles" }, h("h1", { class: "page-title", text: title }), subtitle ? h("div", { class: "page-subtitle" }, subtitle) : null),
    actions.length ? h("div", { class: "pg-header-actions" }, ...actions) : null,
  );
}

/**
 * Soft-disable a button: it keeps focus (a disabled element would drop it), looks disabled
 * (app.css styles aria-disabled), and button() ignores clicks on it.
 */
export function setBusy(el, busy) {
  if (busy) el.setAttribute("aria-disabled", "true");
  else el.removeAttribute("aria-disabled");
}

export function isBusy(el) {
  return el.getAttribute("aria-disabled") === "true";
}

/** Button with an optional leading icon. opts {cls, disabled, title, icon, fk, primary, ghost, danger, small} */
export function button(label, onClick, opts = {}) {
  return h(
    "button",
    {
      type: "button",
      class: ["btn", opts.small !== false && "small", opts.primary && "primary", opts.ghost && "ghost", opts.danger && "danger", opts.cls],
      disabled: Boolean(opts.disabled),
      title: opts.title || null,
      dataset: opts.fk ? { fk: opts.fk } : null,
      onClick: (e) => {
        if (isBusy(e.currentTarget)) return;
        const result = onClick(e);
        if (result && typeof result.catch === "function") {
          result.catch((err) => {
            if (!err || err.name !== "ApiError") console.error(err);   // api.js already showed ApiErrors
          });
        }
      },
    },
    opts.icon ? icon(opts.icon, { size: 14 }) : null,
    h("span", { text: label }),
  );
}

/** Checkbox styled as a switch. onChange(checked, input); return false (or a promise of false) to undo. */
export function switchControl(label, checked, onChange, opts = {}) {
  const input = h("input", {
    type: "checkbox",
    role: "switch",
    class: "pg-switch",
    checked: Boolean(checked),
    disabled: Boolean(opts.disabled),
    id: opts.id || null,
    "aria-label": opts.ariaLabel || null,
    dataset: opts.fk ? { fk: opts.fk } : null,
  });
  let busy = false;
  input.addEventListener("change", async () => {
    if (busy) {
      input.checked = !input.checked;   // one change at a time; focus stays on the switch
      return;
    }
    const wanted = input.checked;
    busy = true;
    input.setAttribute("aria-busy", "true");
    let ok;
    try {
      ok = await onChange(wanted, input);
    } catch (err) {
      console.error(err);
      ok = false;
    }
    if (ok === false && input.isConnected) input.checked = !wanted;
    busy = false;
    input.removeAttribute("aria-busy");
  });
  if (!label) return input;
  return h("label", { class: "pg-switch-label", title: opts.title || null }, input, h("span", { text: label }));
}

/** Plain one-line text for a block body (tokens.displayText when available). */
export function plainText(body) {
  const text = String(body ?? "");
  if (tokens && typeof tokens.displayText === "function") {
    try {
      return String(tokens.displayText(text));
    } catch {
      // fall through to the rough version
    }
  }
  // Rough display_text: prefix gone, tags as names, due and wait tokens dropped.
  return text
    .replace(PREFIX_RE, "")
    .replace(CATEGORY_RE, (m, bracketed, word) => bracketed ?? word ?? m)
    .replace(WAIT_TOKEN_RE, "")
    .replace(DUE_TOKEN_RE, "")
    .replace(/\s+/g, " ")
    .trim();
}

/** Rendered block body (chips, formatting) from tokens.renderInline; plain text without it. */
export function renderBody(body, opts) {
  const text = String(body ?? "");
  if (tokens && typeof tokens.renderInline === "function") {
    try {
      const out = tokens.renderInline(text, opts || {});
      if (out instanceof Node) return out;
    } catch (err) {
      console.error("A note could not render", err);
    }
  }
  return document.createTextNode(plainText(text));
}

/**
 * Search snippet from the server (HTML-escaped text with <mark> tags). Only text and <mark>
 * survive: the markup is parsed in an inert template and rebuilt node by node.
 */
export function snippetNode(html) {
  const tpl = document.createElement("template");
  tpl.innerHTML = String(html ?? ""); // server-escaped snippet; rebuilt below with text and <mark> only
  const out = document.createDocumentFragment();
  const copy = (from, to) => {
    for (const node of Array.from(from.childNodes)) {
      if (node.nodeType === Node.TEXT_NODE) to.append(node.textContent);
      else if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.tagName === "MARK") {
          const mark = document.createElement("mark");
          copy(node, mark);
          to.append(mark);
        } else {
          copy(node, to);
        }
      }
    }
  };
  copy(tpl.content, out);
  return out;
}

/** Hash for a day, or for one block in it: #/day/<day>?focus=<id> (day.js focuses and highlights it). */
export function dayHref(day, blockId) {
  return blockId ? `#/day/${day}?focus=${encodeURIComponent(blockId)}` : `#/day/${day}`;
}

/** Go to a day; with a block id, the day view focuses and highlights that block. */
export function jumpTo(day, blockId) {
  if (blockId && state.currentEditor && state.currentDay === day) {
    emit("day-remote-changed", { date: day, focus: blockId });   // the day is on screen: refetch, then focus
    return;
  }
  navigate(dayHref(day, blockId));
}

/** Small link that jumps to a block in its day. */
export function jumpLink(day, blockId, opts = {}) {
  return h(
    "a",
    {
      class: ["icon-btn", "small", "pg-jump", opts.cls],
      href: dayHref(day, blockId),
      "aria-label": opts.label || `Jump to ${fmt.date(day)}`,
      title: opts.label || `Jump to ${fmt.date(day)}`,
      onClick: (e) => {
        if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        jumpTo(day, blockId);
      },
    },
    icon("corner-down-right", { size: 14 }),
  );
}

/** POST a task status; emits day-remote-changed and tasks-changed. Resolves true on success. */
export async function setTaskStatus(task, status) {
  try {
    await post(`/api/tasks/${encodeURIComponent(task.id)}/status`, { status });
  } catch {
    return false; // api.js showed the error
  }
  emit("day-remote-changed", { date: task.day });
  emit("tasks-changed");
  if (status !== "open") {
    toast(status === "dropped" ? "Task dropped." : "Task marked done.", {
      actions: [{ label: "Undo", onClick: () => setTaskStatus(task, "open") }],
    });
  }
  return true;
}

/** text with the words of query (as typed in Search) wrapped in <mark>, as a fragment; matching is by word start. */
export function markWords(text, query) {
  const out = document.createDocumentFragment();
  const terms = String(query || "").toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  if (!terms.length) {
    out.append(String(text));
    return out;
  }
  const s = String(text);
  const words = /[\p{L}\p{N}]+/gu;
  let pos = 0;
  for (const m of s.matchAll(words)) {
    const word = m[0].toLowerCase();
    if (!terms.some((t) => word.startsWith(t))) continue;
    if (m.index > pos) out.append(s.slice(pos, m.index));
    out.append(h("mark", { text: m[0] }));
    pos = m.index + m[0].length;
  }
  if (pos < s.length) out.append(s.slice(pos));
  return out;
}

/**
 * One task row: checkbox, text (links to the task), category, due, and waiting chips, age or
 * closed date, Jump to day. opts {exceptCategory, hideWait, snippet (server HTML), mark (query words to mark)}
 */
export function taskRow(task, opts = {}) {
  const closed = task.status !== "open";
  const text = task.text || plainText(task.body) || "Untitled task";
  const box = h("input", {
    type: "checkbox",
    class: "pg-check",
    checked: closed,
    "aria-label": closed ? `Reopen: ${text}` : `Mark done: ${text}`,
    dataset: { fk: `task-${task.id}` },
  });
  let busy = false;
  box.addEventListener("change", async () => {
    if (busy) {
      box.checked = !box.checked;
      return;
    }
    busy = true;
    const ok = await setTaskStatus(task, box.checked ? "done" : "open");
    if (!ok && box.isConnected) box.checked = !box.checked;
    busy = false;
  });
  const link = h("a", { class: "pg-task-text", href: `#/task/${encodeURIComponent(task.id)}`, title: "Task details" });
  if (opts.mark) link.append(markWords(text, opts.mark));
  else if (opts.snippet) link.append(snippetNode(opts.snippet));
  else link.textContent = text;

  const chips = [];
  for (const cid of task.categories || []) {
    if (opts.exceptCategory != null && Number(cid) === Number(opts.exceptCategory)) continue;
    const c = catById(cid);
    if (c) chips.push(catChip(c, { href: `#/category/${c.id}` }));
  }
  if (task.due) chips.push(dueChip(task.due, { status: task.status, asOf: todayIso() }));
  if (task.waiting_name && !opts.hideWait) {
    const person = task.waiting_on != null ? personById(task.waiting_on) : resolvePerson(task.waiting_name);
    chips.push(waitChip(task.waiting_name, { href: person ? `#/person/${person.id}` : null }));
  }
  if (task.eff_private) chips.push(chip("Private", { kind: "private", icon: "lock" }));

  let meta;
  if (closed) {
    const when = task.closed_on ? ` ${shortDate(task.closed_on)}` : "";
    meta = h("span", { class: "pg-task-meta", text: `${task.status === "dropped" ? "Dropped" : "Done"}${when}` });
  } else {
    const age = Number(task.age_days) || 0;
    meta = h("span", { class: "pg-task-meta", text: `${age}d`, title: `Opened ${fmt.date(task.opened_on)}, ${plural(age, "day")} ago` });
  }
  return h(
    "li",
    { class: ["pg-task", closed && "is-closed", task.status === "dropped" && "is-dropped"], dataset: { taskId: task.id } },
    box,
    h("div", { class: "pg-task-main" }, link, chips.length ? h("span", { class: "pg-chips" }, chips) : null),
    meta,
    jumpLink(task.day, task.id),
  );
}

export function taskList(tasks, opts = {}) {
  return h("ul", { class: "pg-tasks" }, (tasks || []).map((t) => taskRow(t, opts)));
}

function taskMark(status) {
  const name = status === "done" ? "square-check" : "square";
  const label = status === "done" ? "Done" : status === "dropped" ? "Dropped" : "Open task";
  return h("span", { class: ["pg-mark", `s-${status}`] }, icon(name, { size: 15, label }));
}

function blockLine(block, opts, root) {
  const kind = block.kind || "bullet";
  const status = block.task ? block.task.status : null;
  const line = h("div", {
    class: ["pg-line", `k-${kind}`, kind === "heading" && `h${block.level || 1}`, status && `s-${status}`],
  });
  if (kind === "task") line.append(taskMark(status || "open"));
  else line.append(h("span", { class: "pg-bullet", "aria-hidden": "true" }));
  const body = h("div", { class: "pg-line-body" });
  if (block.conflict_of) body.append(chip("Conflicting copy", { kind: "muted", cls: "pg-conflict" }));
  body.append(h("span", { class: "pg-line-text" }, renderBody(block.body, { base: block.day })));
  if (block.private) body.append(icon("lock", { size: 13, label: "Private", cls: "pg-lock" }));
  line.append(body);
  if (root && opts.jump) line.append(jumpLink(block.day, block.id));
  return line;
}

/**
 * One entry and its children. depth is the level the entry shows at (an empty block is skipped and its
 * children show at its level); data-depth is that depth modulo 3, the marker in pages.css (dot, ring, square).
 */
function appendEntry(list, entry, opts, root, depth) {
  const block = entry.block || {};
  const kids = entry.children || [];
  const empty = !plainText(block.body) && !block.ref_task && block.kind !== "task";
  if (empty) {
    for (const k of kids) appendEntry(list, k, opts, root, depth);
    return;
  }
  const ref = block.ref_task;
  const li = h(
    "li",
    { class: ["pg-node", block.eff_private && "is-private"], dataset: { blockId: block.id, depth: String(depth % 3) } },
    ref ? h(
      "a",
      { class: ["pg-ref", ref.status && ref.status !== "open" && "is-closed"], href: `#/task/${encodeURIComponent(ref.id)}`, title: "Update on this task" },
      `re: ${ref.text || "task"}`,
    ) : null,
    blockLine(block, opts, root),
  );
  if (kids.length) {
    const sub = h("ul", { class: "pg-outline" });
    for (const k of kids) appendEntry(sub, k, opts, false, depth + 1);
    li.append(sub);
  }
  list.append(li);
}

/** Read-only outline of entries ({block, children}). opts {jump: show Jump to day on roots} */
export function outline(entries, opts = {}) {
  const ul = h("ul", { class: "pg-outline pg-root" });
  for (const e of entries || []) appendEntry(ul, e, opts, true, 0);
  return ul;
}

/** A day group: the date (links to the day) above its content. */
export function dayGroup(day, content, extra) {
  return h(
    "section",
    { class: "pg-day", dataset: { day } },
    h("div", { class: "pg-day-head" }, h("a", { class: "pg-day-date", href: `#/day/${day}`, text: fmt.weekdayDate(day) }), extra || null),
    content,
  );
}

/** Copy text with a short confirmation toast. */
export async function copyWithToast(text, done) {
  const ok = await copyText(text);
  toast(ok ? done : "Could not copy. Select the text and press Ctrl+C.", { kind: ok ? "success" : "error" });
  return ok;
}

/**
 * Enter in a text field of a modal's form presses the modal's primary button. The modal's
 * buttons sit outside the form, so the browser's implicit submission would not reach them.
 */
export function enterSubmits(form, dlg) {
  form.addEventListener("submit", (e) => e.preventDefault());
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.defaultPrevented || e.target.tagName !== "INPUT") return;
    e.preventDefault();
    const primary = dlg.el.querySelector(".modal-actions .btn.primary");
    if (primary && !primary.disabled) primary.click();
  });
}

/** Inline error line under a form (role=alert). */
export function errorLine() {
  const el = h("p", { class: "pg-error", role: "alert", hidden: true });
  return {
    el,
    show(text) {
      el.textContent = text;
      el.hidden = !text;
    },
  };
}

/** Message for a page that could not load (404 vs anything else). */
export function loadFailure(err, what, back) {
  const missing = err && err.status === 404;
  return h(
    "div",
    { class: "pg-failure" },
    h("p", { class: "empty", text: missing ? `This ${what} does not exist.` : `This ${what} could not load. ${err && err.message ? err.message : ""}`.trim() }),
    back ? h("p", {}, h("a", { href: back.href, text: back.label })) : null,
  );
}

export function formatToken(name) {
  if (tokens && typeof tokens.formatCategoryToken === "function") {
    try {
      return tokens.formatCategoryToken(name);
    } catch {
      // fall through
    }
  }
  return WORD_NAME_RE.test(name) ? `@${name}` : `@[${name}]`;
}

/** True when text carries a tag for category id (name or alias). */
export function hasTag(text, categoryId) {
  for (const m of String(text || "").matchAll(CATEGORY_RE)) {
    const c = resolveCategory((m[1] ?? m[2] ?? "").trim());
    if (c && Number(c.id) === Number(categoryId)) return true;
  }
  return false;
}

/** Load autocomplete.js and attach it; resolves either way (no autocomplete without the module). */
export async function attachAutocomplete(input, opts = { allowCreate: true }) {
  try {
    const mod = await import("../autocomplete.js");
    if (typeof mod.attachTokenAutocomplete === "function") mod.attachTokenAutocomplete(input, opts);
  } catch (err) {
    if (!isMissingModuleError(err)) console.error("autocomplete.js could not load", err);
  }
}

/**
 * Remap a vendor's folder (POST /api/categories/<id>/remap). onDone(updatedCategory) runs after
 * a successful remap; categories and sync status refresh either way.
 */
export function remapDialog(c, onDone) {
  const rootPath = state.settings.vendors_root || "";
  const input = h("input", {
    class: "input mono",
    id: "remap-path",
    value: c.folder_path || (rootPath ? rootPath + String.fromCharCode(92) : ""),
    spellcheck: "false",
    autocomplete: "off",
  });
  const err = errorLine();
  const form = h(
    "form",
    { class: "pg-form" },
    h("p", { class: "muted", text: "Type the path of a folder inside your Vendors folder. Nothing on disk changes." }),
    h("div", { class: "field" }, h("label", { htmlFor: "remap-path", text: "Folder" }), input),
    err.el,
  );
  const dlg = modal({
    title: `Remap ${c.name}`,
    body: form,
    className: "pg-modal-wide",
    actions: [
      { label: "Cancel", ghost: true },
      {
        label: "Remap",
        primary: true,
        onClick: async () => {
          const path = input.value.trim();
          if (!path) {
            err.show("Type a folder path.");
            return false;
          }
          let updated;
          try {
            updated = await post(`/api/categories/${c.id}/remap`, { folder_path: path }, { quiet: true });
          } catch (e) {
            err.show(e.message || "That folder could not be used.");
            return false;
          }
          refreshCategories().catch(() => {});
          refreshSync().catch(() => {});
          toast(`${c.name} now uses the ${fileName(path)} folder.`, { kind: "success" });
          if (onDone) onDone(updated);
          return true;
        },
      },
    ],
  });
  enterSubmits(form, dlg);
  return dlg;
}

// ---------------------------------------------------------------------------
// Record page
// ---------------------------------------------------------------------------

const drafts = new Map();   // category id -> unsent composer text (kept for the session)

const FIELD_SKIP = new Set(["Title", "End Date", "Non-renewal Notice By", "vendor", "date"]);
const FIELD_LABELS = {
  agreement_id: "Agreement", deadline_type: "Deadline type", recurrence: "Recurrence", owner: "Owner",
  status: "Status", source_file: "Source file",
};

function fieldText(key, value) {
  if (value == null || value === "") return null;
  if (typeof value === "number" && key.includes("$")) return `$${value.toLocaleString("en-US")}`;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  const s = String(value);
  if (/^\d{4}-\d{2}-\d{2}$/.test(s) && parseIso(s)) return fmt.date(s);
  return s;
}

function sourceLabel(source) {
  return source === "tracker" ? "Renewals tracker" : source === "matrix" ? "Contract matrix" : source || "";
}

/**
 * A feed date that is not a date (contract 2: a notice-by cell such as "TBD", or empty) shows its text:
 * "Non-renewal notice by: TBD", or "Non-renewal notice by: not set" when the cell is empty.
 */
function undatedLabel(item) {
  return `${item.label}: ${String(item.date_text || "").trim() || "not set"}`;
}

/** Dated feed items soonest first, then the items without a date (each group keeps the server's order). */
function byDateThenUndated(a, b) {
  if (Boolean(a.date) !== Boolean(b.date)) return a.date ? -1 : 1;
  if (!a.date || a.date === b.date) return 0;
  return a.date < b.date ? -1 : 1;
}

/**
 * The conflict copies a paused vendor's detail names ("OneDrive conflict copy beside the file: Quillstream_Notes-
 * LAPTOP-7Q2.md. Remove it, then resume."), as "a.md, b.md", or "" when it names none.
 */
function conflictCopies(detail) {
  const m = /conflict cop(?:y|ies)\b[^:]*:\s*(.+)$/i.exec(String(detail || "").trim());
  return m ? m[1].replace(/\.?\s*Remove (?:it|them), then resume\.?$/i, "").trim() : "";
}

export async function mount(el, params) {
  const id = Number(params.id);
  const page = h("div", { class: "page rec" });
  el.append(page);
  if (!Number.isInteger(id)) {
    page.append(loadFailure({ status: 404 }, "vendor or topic", { href: "#/library/vendors", label: "Go to the Library" }));
    return {};
  }

  let data = null;
  let alive = true;
  let closedOpen = false;
  const subs = [];
  const head = h("div", { class: "rec-head" });
  const bannerSlot = h("div", { class: "rec-banner-slot" });
  const composerSlot = h("div", { class: "rec-composer-slot" });
  const body = h("div", { class: "rec-body" });
  page.append(head, bannerSlot, composerSlot, body);

  async function load() {
    let next;
    try {
      next = await get(`/api/categories/${id}/record`);
    } catch (err) {
      if (!alive) return;
      if (!data) page.replaceChildren(loadFailure(err, "vendor or topic", { href: "#/library/vendors", label: "Go to the Library" }));
      return;
    }
    if (!alive) return;
    data = next;
    renderAll();
  }
  const reload = debounce(() => load(), 60);

  function cat() {
    return data.category;
  }

  function renderAll() {
    renderHead();
    if (!composerSlot.firstChild) buildComposer();
    else updateComposer();
    renderBody();
  }

  function renderHead() {
    keepFocus(page, drawHead);
  }

  function renderBody() {
    keepFocus(page, drawBody);
  }

  // -- header ---------------------------------------------------------------

  function drawHead() {
    const c = cat();
    const pin = iconButton("pin", `Pin ${c.name} to the sidebar`, togglePin);
    pin.setAttribute("aria-pressed", c.pinned ? "true" : "false");
    pin.classList.toggle("is-on", Boolean(c.pinned));
    pin.dataset.fk = "pin";
    const more = iconButton("more-horizontal", "More actions", (e) => openMore(e.currentTarget));
    more.setAttribute("aria-haspopup", "menu");
    more.dataset.fk = "more";

    const sub = [h("span", { text: c.kind === "vendor" ? "Vendor" : "Topic" })];
    if (c.aliases && c.aliases.length) sub.push(h("span", { class: "rec-aliases", text: `Also ${c.aliases.join(", ")}` }));
    if (c.hidden) sub.push(badge("Hidden"));

    const title = h(
      "h1",
      { class: "page-title rec-title" },
      h("span", { class: `cat-dot cat-${Number(c.color) || 0}`, "aria-hidden": "true" }),
      h("span", { text: c.name }),
    );
    const rows = [h(
      "header",
      { class: "page-header rec-header" },
      h("div", { class: "pg-titles" }, title, h("div", { class: "page-subtitle rec-sub" }, sub)),
      h("div", { class: "pg-header-actions" }, pin, more),
    )];
    const sync = currentSync(c, data.sync);
    if (c.folder_path || offersRemap(c)) {
      rows.push(folderRow(c));
      if (c.folder_path) rows.push(syncRow(c, sync));
    }
    head.replaceChildren(...rows);
    bannerSlot.replaceChildren(...[syncBanner(c, sync)].filter(Boolean));
  }

  /**
   * The vendor's sync state as shown. The category says whether its folder exists (rescan and remap set it);
   * the sync state keeps "folder_missing" until the next write, about 10 seconds after a remap, so while the
   * folder is there that state is shown as pending instead of a missing folder.
   */
  function currentSync(c, sync) {
    if (sync && sync.status === "folder_missing" && !c.folder_missing && c.folder_path) {
      return { ...sync, status: "pending", detail: null };
    }
    return sync;
  }

  /**
   * A vendor with no folder (Add vendor, or "Create vendor" on a tag) offers Remap folder only once a Vendors folder
   * is set up: a remap needs a folder inside it, and a page says nothing about sources never set up. With a folder,
   * Remap stays where it was.
   */
  function offersRemap(c) {
    return c.kind === "vendor" && (Boolean(c.folder_path) || sourceSetUp("vendors"));
  }

  function folderRow(c) {
    if (!c.folder_path) {
      return h("div", { class: "rec-meta-row" }, icon("folder", { cls: "rec-meta-icon" }),
        h("span", { class: "muted", text: "No vendor folder. Remap to link one." }),
        h("span", { class: "spacer" }), button("Remap folder", remap, { icon: "folder", fk: "remap" }));
    }
    const actions = c.folder_missing
      ? [button("Remap folder", remap, { icon: "folder", fk: "remap" })]
      : [
        button("Open folder", () => openTarget("folder"), { icon: "folder", fk: "open-folder" }),
        button("Open notes file", () => openTarget("notes_file"), {
          icon: "file-text",
          fk: "open-notes",
          disabled: !c.notes_filename,
          title: c.notes_filename ? c.notes_filename : "No notes file yet",
        }),
      ];
    return h(
      "div",
      { class: "rec-meta-row rec-folder-row" },
      icon("folder", { cls: "rec-meta-icon" }),
      h("span", { class: "rec-path mono", title: c.folder_path }, h("bdi", { dir: "ltr", text: c.folder_path })),
      c.folder_missing ? badge("Folder missing", "danger") : null,
      h("span", { class: "rec-meta-actions" }, actions),
    );
  }

  function syncRow(c, sync) {
    const status = sync ? sync.status : c.sync_enabled ? "none" : "off";
    // A vendor's pause has the banner below (syncBanner) to say why, so this line says only "Paused".
    const label = c.kind === "vendor" && String(status).startsWith("paused_") ? "Paused" : syncLabel(status);
    const bits = [label];
    if (sync && sync.last_written_at && status !== "off") bits.push(`last written ${stamp(sync.last_written_at)}`);
    const file = (sync && fileName(sync.path)) || c.notes_filename;
    const mode = state.sync && state.sync.mode;
    const note = mode === "dry_run" ? "Dry run is on in Settings." : mode === "off" ? "Vendor sync is off in Settings." : null;
    return h(
      "div",
      { class: "rec-meta-row" },
      h("span", { class: "rec-meta-icon rec-dot" }, dot(status, { label })),
      h("span", { class: "rec-sync-text" }, bits.join(", ")),
      file ? h("span", { class: "rec-file mono", text: file, title: sync && sync.path ? sync.path : file }) : null,
      note ? h("span", { class: "muted rec-sync-note", text: note }) : null,
      h("span", { class: "spacer" }),
      switchControl("Sync notes file", c.sync_enabled, (on) => setSyncEnabled(on), {
        disabled: !c.folder_path || c.folder_missing,
        title: "Keep this vendor's notes file current in its folder",
        fk: "sync-switch",
      }),
    );
  }

  /**
   * The banner says why once. The server's detail for a pause or a missing folder restates the reason
   * ("Edited outside the app"), so it is not shown under the sentence; what only the detail says goes into the
   * sentence: the conflict copies it names, and an error's reason when last_error is empty.
   */
  function syncBanner(c, sync) {
    if (!sync || c.kind !== "vendor") return null;
    const file = fileName(sync.path) || c.notes_filename || "The notes file";
    const actions = [];
    let text;
    let kind = "warn";
    switch (sync.status) {
      case "paused_edited":
        text = `${file} was changed outside SAM Daybook, so the app stopped updating it. Open the file to check the `
          + `change, then overwrite it with the app's version or stop syncing ${c.name}.`;
        actions.push(["Open file", () => openTarget("notes_file")], ["Overwrite with app version", overwrite, "primary"], ["Stop syncing this vendor", stopSync]);
        break;
      case "paused_exists":
        text = `A file named ${file} was already in the folder, so the app is not touching it. Open it to check, then `
          + `overwrite it with the app's version or stop syncing ${c.name}.`;
        actions.push(["Open file", () => openTarget("notes_file")], ["Overwrite with app version", overwrite, "primary"], ["Stop syncing this vendor", stopSync]);
        break;
      case "paused_conflict": {
        // No Overwrite here: the app never writes beside a conflict copy, so it would change nothing (SPEC 8.2 rule 5).
        const copies = conflictCopies(sync.detail);
        const several = copies.includes(", ");
        text = copies
          ? `${several ? `OneDrive conflict copies (${copies}) sit` : `A OneDrive conflict copy, ${copies}, sits`} beside ${file}, so sync is paused for ${c.name}. Remove the ${several ? "copies" : "copy"}, then check again.`
          : `A OneDrive conflict copy sits beside ${file}, so sync is paused for ${c.name}. Remove the copy, then check again.`;
        actions.push(["Open folder", () => openTarget("folder")], ["Check again", resume, "primary"], ["Stop syncing this vendor", stopSync]);
        break;
      }
      case "error": {
        // The server's detail says whether and when it tries again (jobs: "Retrying on the next change or in 10 minutes.")
        kind = "error";
        const why = String(sync.last_error || sync.detail || "").trim().replace(/[.\s]+$/, "");
        text = `${file} could not be written${why ? `: ${why}` : ""}.`;
        actions.push(["Try again", resume], ["Open folder", () => openTarget("folder")]);
        break;
      }
      case "folder_missing":
        kind = "error";
        text = `The ${c.folder_name || c.name} folder is not where it was. It may have been renamed or moved, or the drive `
          + "is not connected. Nothing is written until you remap it.";
        actions.push(["Remap folder", remap]);
        break;
      default:
        return null;
    }
    return h(
      "div",
      { class: ["banner", kind, "rec-banner"], role: "alert" },
      icon(kind === "error" ? "circle-alert" : "triangle-alert", { cls: "banner-icon" }),
      h("div", { class: "banner-text" }, h("div", { text })),
      h("div", { class: "banner-actions" }, actions.map(([label, fn, style]) => h("button", {
        type: "button",
        class: ["btn", "small", style === "primary" && "primary"],
        text: label,
        dataset: { fk: `banner-${label}` },
        onClick: fn,
      }))),
    );
  }

  function openMore(anchor) {
    const c = cat();
    const items = [
      { label: c.pinned ? "Unpin from sidebar" : "Pin to sidebar", icon: c.pinned ? "pin-off" : "pin", onSelect: togglePin },
      { label: c.hidden ? "Show in the Library" : "Hide from the Library", icon: c.hidden ? "eye" : "eye-off", onSelect: toggleHidden },
    ];
    if (offersRemap(c)) items.push({ label: "Remap folder", icon: "folder", onSelect: remap });
    items.push({ separator: true }, { label: "Edit in Settings", icon: "settings", onSelect: () => navigate("#/settings") });
    menu(anchor, items, { placement: "bottom-end", label: "Record actions" });
  }

  async function patchCategory(body) {
    try {
      data.category = await patch(`/api/categories/${id}`, body);
    } catch {
      return false;
    }
    refreshCategories().catch(() => {});
    if (alive) renderHead();
    return true;
  }

  async function togglePin() {
    const c = cat();
    if (await patchCategory({ pinned: !c.pinned })) {
      toast(c.pinned ? `Unpinned ${c.name}.` : `Pinned ${c.name} to the sidebar.`);
    }
  }

  async function toggleHidden() {
    const c = cat();
    const hide = !c.hidden;
    if (await patchCategory({ hidden: hide })) {
      toast(hide ? `${c.name} is hidden from the Library.` : `${c.name} shows in the Library again.`, {
        actions: hide ? [{ label: "Undo", onClick: () => patchCategory({ hidden: false }) }] : [],
      });
    }
  }

  async function setSyncEnabled(enabled) {
    const ok = await patchCategory({ sync_enabled: enabled });
    if (!ok) return false;
    refreshSync().catch(() => {});
    reload();
    return true;
  }

  async function openTarget(target) {
    try {
      await post("/api/open", { target, category_id: id });
    } catch {
      // api.js showed why (for example, the folder is missing)
    }
  }

  async function overwrite() {
    const c = cat();
    const file = fileName(data.sync && data.sync.path) || c.notes_filename || "the notes file";
    const ok = await confirm(
      "The app replaces the file with its own version. Changes made outside the app are lost, unless the folder keeps "
        + "file history (OneDrive does).",
      { title: `Overwrite ${file}?`, okLabel: "Overwrite file", cancelLabel: "Leave as is", danger: true },
    );
    if (!ok) return;
    await syncAction("overwrite", `${file} now matches the app.`);
  }

  async function resume() {
    await syncAction("resume", "Checked again.");
  }

  async function stopSync() {
    const c = cat();
    const ok = await syncAction("stop", `Stopped syncing ${c.name}. The notes file stays in the folder.`, [
      { label: "Undo", onClick: () => setSyncEnabled(true) },
    ]);
    if (ok) {
      data.category = { ...cat(), sync_enabled: false };
      refreshCategories().catch(() => {});
      if (alive) renderHead();
    }
  }

  async function syncAction(action, message, actions) {
    let vendor;
    try {
      vendor = await post(`/api/sync/${id}/${action}`, {});
    } catch {
      return false;
    }
    if (!alive) return true;
    if (vendor && typeof vendor === "object") data.sync = vendor;
    renderHead();
    refreshSync().catch(() => {});
    // The answer says whether it worked: a vendor still paused or failing is reported as such, never as done.
    const problem = action === "stop" ? null : syncProblem(vendor);
    if (problem) toast(problem, { kind: "warn" });
    else toast(message, { kind: actions ? "info" : "success", actions: actions || [] });
    return !problem;
  }

  /** Why the vendor is still not syncing after an action, or null when it is fine now. */
  function syncProblem(v) {
    const status = v && typeof v === "object" ? v.status : null;
    const detail = v && v.detail ? ` ${String(v.detail).replace(/[.\s]+$/, "")}.` : "";
    if (status === "paused_conflict") return `Still paused: a OneDrive conflict copy sits beside the notes file. Remove it, then check again.${detail}`;
    if (status === "paused_edited" || status === "paused_exists") return `Still paused: the notes file was not written.${detail}`;
    if (status === "error") return `Still not written${v.last_error ? `: ${String(v.last_error).replace(/[.\s]+$/, "")}` : ""}.`;
    if (status === "folder_missing") return "The folder is still not where it was, so nothing is written. Remap it to sync this vendor.";
    return null;
  }

  function remap() {
    remapDialog(cat(), (updated) => {
      data.category = updated;
      reload();
      // The vendor syncs about 10 seconds after a remap: show the result then, not at the next 30 s poll.
      setTimeout(() => {
        if (!alive) return;
        refreshSync().catch(() => {});
        reload();
      }, 11000);
    });
  }

  // -- composer -------------------------------------------------------------

  let composerInput = null;

  async function buildComposer() {
    const c = cat();
    const input = h("input", {
      class: "input rec-composer-input",
      type: "text",
      placeholder: `Add a note to ${c.name}`,
      "aria-label": `Add a note to ${c.name}`,
      autocomplete: "off",
      value: drafts.get(id) || "",
    });
    composerInput = input;
    let busy = false;   // declared before the await below: Add may be clicked while autocomplete loads
    const add = h("button", { type: "button", class: "btn rec-composer-add", text: "Add", onClick: () => submit() });
    const hint = h("p", { class: "rec-composer-hint meta", text: "Enter adds a tagged bullet to today's note. Start with [ ] to make a task." });
    composerSlot.replaceChildren(h("div", { class: "rec-composer" }, icon("message-square-plus", { cls: "rec-composer-icon" }), input, add), hint);
    input.addEventListener("input", () => {
      if (input.value) drafts.set(id, input.value);
      else drafts.delete(id);
    });
    // Autocomplete first, so its Enter (pick a suggestion) runs before ours and can preventDefault. A due: token that
    // already means a date ("due:tue") takes one Enter, as in quick add: the composer is not a form, so the autocomplete
    // calls submit once the date is in, and stops that Enter, so the handler below does not send the note again.
    await attachAutocomplete(input, { allowCreate: true, submitTypedDate: () => submit() });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !e.defaultPrevented) {
        e.preventDefault();
        submit();
      }
    });

    async function submit() {
      const raw = input.value.trim();
      if (!raw || busy) return;
      busy = true;
      setBusy(add, true);
      // Clear at once, so text typed while the request runs (the next note) is never wiped; the draft keeps
      // the note until the server has it, so leaving the page meanwhile loses nothing either.
      input.value = "";
      drafts.set(id, raw);
      try {
        const block = await post(`/api/categories/${id}/note`, { text: withTag(raw) });
        if (drafts.get(id) === raw) drafts.delete(id);
        emit("day-remote-changed", { date: block && block.day ? block.day : todayIso() });
        if (block && block.task) emit("tasks-changed");
        toast("Added to today's note.", {
          kind: "success",
          actions: block && block.id ? [{ label: "Show", onClick: () => jumpTo(block.day, block.id) }] : [],
        });
        reload();
      } catch {
        // api.js showed the error. Never drop the note: it goes back in front of anything typed since.
        const typed = input.value;
        const typedDraft = drafts.get(id);
        const later = typed || (typedDraft && typedDraft !== raw ? typedDraft : "");
        const back = later ? `${raw} ${later}` : raw;
        input.value = back;
        drafts.set(id, back);
        if (input.isConnected) input.setSelectionRange(back.length, back.length);
      } finally {
        busy = false;
        setBusy(add, false);
        if (input.isConnected) input.focus();
      }
    }
  }

  function updateComposer() {
    if (!composerInput) return;
    const label = `Add a note to ${cat().name}`;
    composerInput.placeholder = label;
    composerInput.setAttribute("aria-label", label);
  }

  /** The server puts the tag in front; for a task or heading it goes after the prefix instead. */
  function withTag(text) {
    const m = PREFIX_RE.exec(text);
    if (!m || hasTag(text, id)) return text;
    const c = cat();
    return `${m[0]}${c.token || formatToken(c.name)} ${text.slice(m[0].length)}`;
  }

  // -- sections -------------------------------------------------------------

  function drawBody() {
    body.replaceChildren(keyDatesSection(), openTasksSection(), timelineSection(), closedSection(), peopleSection());
  }

  function keyDatesSection() {
    // Without a renewals tracker or a contract matrix there are no dates to show and no rows to link (state.sources)
    if (!sourceSetUp("tracker") && !sourceSetUp("matrix")) return h("div", { hidden: true });
    const c = cat();
    // Items without a date (a notice-by cell that is not a date) come after the dated ones (contract 2).
    const items = (data.key_dates || []).slice().sort(byDateThenUndated);
    const groups = new Map();
    for (const it of items) {
      if (!groups.has(it.row_key)) groups.set(it.row_key, []);
      groups.get(it.row_key).push(it);
    }
    const linkBtn = button("Link a row", (e) => openLinkPicker(e.currentTarget), { icon: "link", ghost: true, fk: "link-row" });
    linkBtn.setAttribute("aria-haspopup", "dialog");
    const asOf = data.feed_as_of ? `From the renewals tracker and contract matrix, as of ${fmt.dateTime(data.feed_as_of)}.` : "The renewal dates feed has not loaded yet.";
    const cards = [];
    for (const [rowKey, list] of groups) cards.push(feedCard(rowKey, list, c));
    return h(
      "section",
      { class: "section rec-section", "aria-label": "Key dates" },
      sectionHead("Key dates", items.length, linkBtn),
      h("p", { class: "meta rec-asof", text: asOf }),
      cards.length ? h("div", { class: "rec-feed-list" }, cards)
        : emptyState(`No dates in the renewals tracker or contract matrix match ${c.name}. Link a row to add one.`),
    );
  }

  function feedCard(rowKey, list, c) {
    const first = list[0];
    const manual = list.some((it) => it.link === "manual");
    const unlink = iconButton("unlink", `Unlink ${first.title} from ${c.name}`, () => setLink(rowKey, "unlink", manual ? "link" : "clear", first.title), { small: true });
    unlink.dataset.fk = `unlink-${rowKey}`;
    const metaBits = [sourceLabel(first.source), first.status].filter(Boolean).join(", ");
    const rows = list.map((it) => {
      const flags = (it.flags || []).map((f) => badge(f, "warn"));
      if (it.past_due && it.date) flags.unshift(badge("Past due", "danger"));
      const mk = button("Make task", (e) => makeTask(it, e.currentTarget), { ghost: true, icon: "plus", fk: `mk-${it.key}` });
      if (!it.date) {
        // No date to show: "Non-renewal notice by: TBD" across the label and date columns; the task gets no due date.
        mk.setAttribute("aria-label", `Make task without a due date: ${it.label}`);
        mk.title = "Add a task without a due date to today's note";
        return h(
          "li",
          { class: ["rec-date", "is-undated"] },
          h("span", { class: "rec-date-label", text: undatedLabel(it) }),
          h("span", { class: "rec-date-flags" }, flags),
          mk,
        );
      }
      mk.setAttribute("aria-label", `Make task: ${it.label}, ${fmt.date(it.date)}`);
      return h(
        "li",
        { class: ["rec-date", it.past_due && "is-past"] },
        h("span", { class: "rec-date-label", text: it.label }),
        h("span", { class: "rec-date-when" }, h("span", { text: fmt.date(it.date) }), h("span", { class: "muted", text: ` ${relDays(it.date)}` })),
        flags.length ? h("span", { class: "rec-date-flags" }, flags) : h("span", { class: "rec-date-flags" }),
        mk,
      );
    });
    // End Date and Non-renewal Notice By show as rows (a notice-by value that is not a date as its text, contract 2);
    // without such a row (an older answer), the cell stays in Details.
    const shown = new Set(list.map((it) => it.kind));
    const skip = (k) => FIELD_SKIP.has(k) && !((k === "End Date" && !shown.has("end")) || (k === "Non-renewal Notice By" && !shown.has("notice")));
    const fields = Object.entries(first.fields || {})
      .filter(([k]) => !skip(k))
      .map(([k, v]) => [FIELD_LABELS[k] || k, fieldText(k, v)])
      .filter(([, v]) => v != null);
    const details = fields.length
      ? h("details", { class: "rec-fields" }, h("summary", { text: "Details" }),
        h("dl", {}, fields.map(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })])))
      : null;
    return h(
      "div",
      { class: "rec-feed", dataset: { rowKey } },
      h(
        "div",
        { class: "rec-feed-head" },
        h("span", { class: "rec-feed-title", text: first.title }),
        h("span", { class: "meta", text: metaBits }),
        manual ? badge("Linked by hand", "accent") : null,
        h("span", { class: "spacer" }),
        unlink,
      ),
      h("ul", { class: "rec-dates" }, rows),
      details,
      first.as_of && first.as_of !== data.feed_as_of ? h("p", { class: "meta", text: `As of ${fmt.dateTime(first.as_of)}` }) : null,
    );
  }

  async function setLink(rowKey, action, undoAction, title) {
    let r;
    try {
      r = await post(`/api/categories/${id}/feed-links`, { row_key: rowKey, action });
    } catch {
      return;
    }
    if (!alive) return;
    data.key_dates = (r && r.key_dates) || [];
    renderBody();
    if (action === "unlink") {
      toast(`Unlinked ${title}.`, { actions: [{ label: "Undo", onClick: () => setLink(rowKey, undoAction, null, title) }] });
    } else if (action === "link") {
      toast(`Linked ${title}.`, { kind: "success" });
    }
  }

  async function makeTask(item, btn) {
    setBusy(btn, true);
    try {
      const block = await post("/api/feed/make-task", { key: item.key });
      emit("day-remote-changed", { date: block && block.day ? block.day : todayIso() });
      emit("tasks-changed");
      toast("Task added to today's note.", {
        kind: "success",
        actions: block && block.id ? [{ label: "Show", onClick: () => jumpTo(block.day, block.id) }] : [],
      });
    } catch {
      // api.js showed the error
    } finally {
      setBusy(btn, false);
    }
  }

  function openLinkPicker(anchor) {
    const c = cat();
    const input = h("input", {
      class: "input",
      type: "search",
      placeholder: "Search renewals tracker and matrix rows",
      "aria-label": "Search renewals tracker and matrix rows",
      autocomplete: "off",
    });
    const list = h("ul", { class: "rec-link-list", "aria-live": "polite" });
    const content = h("div", { class: "rec-link" }, h("div", { class: "popover-head" }, h("span", { class: "popover-title", text: `Link a row to ${c.name}` })), input, list);
    const pop = popover(anchor, content, { placement: "bottom-end", className: "rec-link-pop", label: `Link a row to ${c.name}` });
    if (pop.closed) return;
    let seq = 0;
    const search = debounce(async () => {
      const mine = ++seq;
      const q = input.value.trim();
      let rows;
      try {
        rows = (await get("/api/feed/rows", { q })).rows || [];
      } catch {
        rows = null;
      }
      if (mine !== seq || pop.closed) return;
      list.replaceChildren();
      if (!rows) list.append(h("li", {}, emptyState("Rows could not load.")));
      else if (!rows.length) list.append(h("li", {}, emptyState(q ? "No rows match." : NO_FEED_ROWS)));
      for (const row of (rows || []).slice(0, 50)) {
        const linked = (row.links || []).some((l) => Number(l.category_id) === id && l.mode !== "unlink");
        const dates = (row.items || []).slice().sort(byDateThenUndated).slice(0, 2)
          .map((it) => (it.date ? `${it.label} ${shortDate(it.date)}` : undatedLabel(it))).join(", ");
        list.append(h(
          "li",
          { class: "rec-link-row" },
          h("div", { class: "rec-link-text" }, h("div", { class: "rec-link-title", text: row.title }),
            h("div", { class: "meta", text: [sourceLabel(row.source), row.status, dates].filter(Boolean).join(", ") })),
          linked
            ? h("span", { class: "meta rec-linked" }, icon("check", { size: 14 }), "Linked")
            : button("Link", async () => {
              pop.close();
              await setLink(row.row_key, "link", null, row.title);
            }, { cls: "rec-link-btn" }),
        ));
      }
      pop.reposition();
    }, 150);
    input.addEventListener("input", search);
    search();
    input.focus();
  }

  function openTasksSection() {
    const c = cat();
    const tasks = data.open_tasks || [];
    return h(
      "section",
      { class: "section rec-section", "aria-label": "Open tasks" },
      sectionHead("Open tasks", tasks.length),
      tasks.length ? taskList(tasks, { exceptCategory: c.id }) : emptyState(`No open tasks for ${c.name}.`),
    );
  }

  function timelineSection() {
    const c = cat();
    const days = data.timeline || [];
    const token = c.token || formatToken(c.name);
    return h(
      "section",
      { class: "section rec-section", "aria-label": "Timeline" },
      sectionHead("Timeline", null),
      days.length
        ? h("div", { class: "rec-timeline" }, days.map((d) => dayGroup(d.day, outline(d.entries, { jump: true }))))
        : emptyState(`Nothing tagged yet. Type ${token} in any note to add it here.`),
    );
  }

  function closedSection() {
    const c = cat();
    const tasks = data.closed_tasks || [];
    const det = h(
      "details",
      { class: "section rec-section rec-closed", open: closedOpen && tasks.length > 0 },
      h("summary", { class: "pg-summary" }, h("span", { class: "section-title" }, "Closed tasks", h("span", { class: "badge pg-count", text: String(tasks.length) }))),
      tasks.length ? taskList(tasks, { exceptCategory: c.id }) : emptyState("No closed tasks yet."),
    );
    det.addEventListener("toggle", () => {
      closedOpen = det.open;
    });
    return det;
  }

  function peopleSection() {
    const c = cat();
    const people = data.people || [];
    if (c.kind !== "vendor" && !people.length) return h("div", { hidden: true });
    return h(
      "section",
      { class: "section rec-section", "aria-label": "People" },
      sectionHead("People", people.length),
      people.length
        ? h("ul", { class: "list rec-people" }, people.map((p) => h(
          "li",
          { class: ["rec-person", p.active === false && "is-inactive"] },
          h("a", { class: "rec-person-name", href: `#/person/${p.id}`, text: p.name }),
          h("span", { class: "muted rec-person-role", text: [p.role, p.active === false ? "inactive" : null].filter(Boolean).join(", ") }),
          h("span", { class: "spacer" }),
          p.email ? h("span", { class: "rec-person-email mono", text: p.email }) : null,
          p.email ? iconButton("copy", `Copy email for ${p.name}`, () => copyWithToast(p.email, "Email copied."), { small: true }) : null,
        )))
        : emptyState(`No people linked to ${c.name}. Open a person and set Linked vendor to ${c.name}.`),
    );
  }

  // -- live updates ---------------------------------------------------------

  subs.push(on("tasks-changed", () => reload()));
  subs.push(on("today-changed", () => reload()));
  subs.push(on("categories-changed", () => {
    if (!data) return;
    const c = catById(id);
    if (!c) return;
    const before = JSON.stringify(cat());
    data.category = { ...cat(), ...c };
    if (JSON.stringify(cat()) !== before) {
      renderHead();
      updateComposer();
    }
  }));
  subs.push(on("sync-changed", () => {
    if (!data || !state.sync || !Array.isArray(state.sync.vendors)) return;
    const v = state.sync.vendors.find((x) => Number(x.category_id) === id);
    if (!v) return;
    const before = JSON.stringify(data.sync);
    if (JSON.stringify(v) !== before) {
      data.sync = { ...v };
      // The first write names the notes file: Open notes file works from now on (the name never changes).
      if (!cat().notes_filename && v.last_written_at && v.path) data.category = { ...cat(), notes_filename: fileName(v.path) };
      renderHead();
    }
  }));

  await load();
  return {
    unmount() {
      alive = false;
      reload.cancel();
      subs.forEach((off) => off());
    },
  };
}
