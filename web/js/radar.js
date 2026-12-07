// radar.js: the Radar panel beside the note (SPEC 7.2) and the task actions the task page shares.
//
// mountRadar(el) fills <aside id="radar">: "Radar  14 open  3 late", By date / By category / By task tabs
// (setting radar_mode), a Now / As of toggle when a past day is shown (state.radarAsOf, event
// "radar-asof"), quick add with token autocomplete (POST /api/tasks/quick), and the task groups.
// It reloads on tasks-changed, day-saved, today-changed, and radar-asof (and on connection-restored after a
// load failed), and emits "radar-counts" {counts, isNow, asOf} after every load (the day header shows the now counts).
// As of a past day it adds "Closed that day" from the answer's "closed" list (GET /api/radar).
//
// By task shows the tasks as one outline of nested lists: a family is a top-level task and every listed task
// under it, families in the order of their first task in the server's list (so an overdue subtask brings its
// family up), each task under its parent (the last of its "ancestors"), siblings in note order ("outline").
// A task above listed ones that is not listed itself (closed) stays as a muted context row linking to its task
// page: no check box, no actions, no data-id, and not in the Up and Down order.
//
// Rows: checkbox, text (a link to the block, #/day/<day>?focus=<id>), "in: <parent task>" for a subtask (not in
// By task, where the parent is right above), category, due and waiting chips, age. The task list is one Tab
// stop: Up and Down move between tasks in the order shown, Enter jumps to the note, Space marks done, U adds an
// update, D edits the due date, W edits waiting on, Delete drops, O opens the record, and the period or context
// menu key lists every action. As of a past day the rows point at their own hint (radar-keys-asof): status
// changes only in Now; Enter, U, D, W and O still work. A row the keys, a reload, or a quick add bring into view
// stops below the sticky header (Home scrolls to the top).
//
// Task actions exported for views/task.js: setTaskStatus, editDue, editWaiting, addUpdate,
// openRecord, jumpToTask, taskMenu, blockHref.

import { h, fmt, addDays, debounce, nameKey, plural, clamp } from "./util.js";
import { icon, iconButton, catChip, dueChip, waitChip, popover, menu, toast, datePicker, emptyState, loadProblem } from "./ui.js";
import { state, on, emit, saveSetting, catById, personById, resolvePerson, refreshPeople, setRadarAsOf, toggleRadar } from "./state.js";
import { get, post } from "./api.js";
import { navigate, current, onRouteChange, isMissingModuleError } from "./router.js";

const enc = encodeURIComponent;
const KEYS_HINT_ID = "radar-keys";
const ASOF_HINT_ID = "radar-keys-asof";   // the As of view's rows: Space, X and Delete only say to switch to Now
const PENDING_MS = 10000;
const PARENT_CHARS = 40;    // a subtask's "in: <parent task>" is cut to about this many characters
// The radar_mode values with their tabs, in tab order.
const MODES = [["date", "By date"], ["category", "By category"], ["task", "By task"]];

let root = null;
let topEl = null;           // the sticky header (.radar-top) over the top of the scrolling panel
let countsEl = null;
let tabsEl = null;
let asOfEl = null;
let addInput = null;
let listEl = null;
let data = null;            // last GET /api/radar answer
let failed = false;         // the last load failed: it loads again when the server answers again
let loadSeq = 0;
let shownDay = null;        // the date the day view shows, or null on other pages
let activeId = null;        // the row that holds the list's Tab stop
let flashId = null;         // a row to highlight after the next render (quick add)
let adding = false;
const pending = new Map();  // task id -> {status, until}: changed here, not confirmed by a reload yet

const refresh = debounce(() => load(), 200);

// ---------------------------------------------------------------------------
// Mount
// ---------------------------------------------------------------------------

/** Build the Radar panel inside el (the <aside id="radar">) and load it. */
export async function mountRadar(el) {
  root = el;
  build();
  const route = current();
  shownDay = route.name === "day" ? route.params.date : state.currentDay || null;

  on("tasks-changed", () => refresh());
  on("day-saved", () => refresh());
  on("today-changed", () => {
    followDay();
    renderAsOf();
    refresh();
  });
  on("radar-asof", () => {
    renderAsOf();
    load();
  });
  on("day-shown", ({ date } = {}) => setShownDay(date || null));
  onRouteChange(({ name, params }) => setShownDay(name === "day" ? params.date : null));
  on("categories-changed", rerender);
  on("people-changed", rerender);
  on("settings-changed", ({ key } = {}) => {
    if (!key || key === "radar_mode") rerender();
  });
  on("connection-restored", () => {
    if (failed) load();
  });

  followDay();
  await load();
}

function build() {
  countsEl = h("div", { class: "radar-counts" });
  tabsEl = h("div", { class: "tabs radar-tabs", role: "tablist", "aria-label": "Group tasks" });
  tabsEl.addEventListener("keydown", onTabsKey);
  asOfEl = h("div", { class: "tabs radar-asof", role: "group", "aria-label": "Radar date", hidden: true });
  addInput = h("input", {
    class: "input radar-add-input",
    type: "text",
    placeholder: "Add a task",
    "aria-label": "Add a task to today's note",
    title: "Adds a task to today's note. @ tags, due: and wait: work here too.",
    autocomplete: "off",
    spellcheck: "false",
    enterkeyhint: "done",
  });
  // Escape only closes the token list (SPEC 7.8); it never erases what was typed.
  const form = h("form", { class: "radar-add", onSubmit: onQuickAdd }, icon("plus", { cls: "radar-add-icon" }), addInput);
  listEl = h("div", { class: "radar-groups" });
  listEl.addEventListener("focusin", (e) => {
    const link = e.target && e.target.closest ? e.target.closest(".radar-text") : null;
    if (link) setActiveLink(link);
  });

  topEl = h(
    "div",
    { class: "radar-top" },
    h(
      "div",
      { class: "radar-head" },
      h("h2", { class: "radar-title", text: "Radar" }),
      countsEl,
      iconButton("panel-right-close", "Hide radar (Ctrl+J)", () => toggleRadar(false), { small: true, cls: "radar-hide" }),
    ),
    h("div", { class: "radar-controls" }, tabsEl, asOfEl),
    form,
  );
  root.replaceChildren(h(
    "div",
    { class: "radar-panel" },
    topEl,
    h("p", {
      class: "sr-only",
      id: KEYS_HINT_ID,
      text: "Up and Down move between tasks. Enter jumps to the note, Space marks done, U adds an update, "
        + "D edits the due date, W edits waiting on, Delete drops, O opens the record, period lists all actions.",
    }),
    h("p", {
      class: "sr-only",
      id: ASOF_HINT_ID,
      text: "This is the radar as of a past day: marking done, reopening and dropping work only in Now. "
        + "Up and Down move between tasks. Enter jumps to the note, U adds an update, D edits the due date, "
        + "W edits waiting on, O opens the record, period lists the other actions.",
    }),
    listEl,
  ));
  attachAutocomplete(addInput);
  renderTabs();
  renderAsOf();
}

/**
 * Token autocomplete for quick add (autocomplete.js, fe-editor). Loaded on its own so the panel and
 * the task page keep working if that module is missing or fails; quick add then takes plain tokens.
 * A due: token that already means a date ("due:tue") takes one Enter: the date goes in and the task is added.
 */
async function attachAutocomplete(input) {
  try {
    const mod = await import("./autocomplete.js");
    mod.attachTokenAutocomplete(input, { allowCreate: true, submitTypedDate: true });
  } catch (err) {
    if (!isMissingModuleError(err)) console.error("Token autocomplete could not start", err);
  }
}

// ---------------------------------------------------------------------------
// Shown day and the as-of toggle
// ---------------------------------------------------------------------------

function setShownDay(day) {
  if (day === shownDay) return;
  shownDay = day;
  followDay();
  renderAsOf();
}

/** In as-of mode the radar follows the day view: another past day moves it, today or later ends it. */
function followDay() {
  const asOf = state.radarAsOf;
  if (!asOf || !shownDay || shownDay === asOf) return;
  setRadarAsOf(state.today && shownDay < state.today ? shownDay : null);
}

let asOfTarget = null;   // the day the As of button stands for

/** Now / As of buttons, updated in place (every reload redraws the panel; keyboard focus stays on them). */
function renderAsOf() {
  if (!asOfEl) return;
  const asOf = state.radarAsOf;
  const past = shownDay && state.today && shownDay < state.today ? shownDay : null;
  asOfTarget = asOf || past;
  asOfEl.hidden = !asOfTarget;
  if (!asOfTarget) return;
  if (asOfEl.children.length !== 2) {
    asOfEl.replaceChildren(
      segment("Now", () => {
        if (state.radarAsOf) setRadarAsOf(null);
      }),
      segment("", () => {
        if (!state.radarAsOf && asOfTarget) setRadarAsOf(asOfTarget);
      }),
    );
  }
  const [now, then] = asOfEl.children;
  then.textContent = `As of ${fmt.date(asOfTarget)}`;
  for (const [b, pressed] of [[now, !asOf], [then, Boolean(asOf)]]) {
    b.classList.toggle("active", pressed);
    b.setAttribute("aria-pressed", pressed ? "true" : "false");
  }
}

function segment(text, onClick) {
  return h("button", { type: "button", class: "tab", text, onClick });
}

// ---------------------------------------------------------------------------
// Tabs: By date / By category / By task
// ---------------------------------------------------------------------------

function radarMode() {
  const mode = state.settings.radar_mode;
  return MODES.some(([key]) => key === mode) ? mode : "date";
}

/** By date / By category / By task tabs, built once and updated in place, so keyboard focus survives a reload. */
function renderTabs() {
  const mode = radarMode();
  if (!tabsEl.children.length) {
    tabsEl.append(...MODES.map(([key, label]) => h("button", {
      type: "button",
      role: "tab",
      class: "tab",
      dataset: { mode: key },
      text: label,
      onClick: () => setMode(key),
    })));
  }
  for (const b of tabsEl.children) {
    const on = b.dataset.mode === mode;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;
  }
}

function setMode(mode) {
  if (mode !== radarMode()) saveSetting("radar_mode", mode);
}

/**
 * Tab keys: ArrowRight and ArrowLeft go to the next or previous tab and wrap around, Home and End to the first and
 * last; each switches the view and keeps focus on the new tab. Keys with a modifier are left to the app (Alt+Home
 * opens today, Alt+Left the day before).
 */
function onTabsKey(e) {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const keys = MODES.map(([key]) => key);
  const from = e.target && e.target.closest ? e.target.closest("[data-mode]") : null;
  const i = Math.max(0, keys.indexOf(from ? from.dataset.mode : radarMode()));
  const j = { ArrowRight: i + 1, ArrowLeft: i - 1 + keys.length, Home: 0, End: keys.length - 1 }[e.key];
  if (j === undefined) return;
  e.preventDefault();
  const next = keys[j % keys.length];
  setMode(next);
  const tab = tabsEl.querySelector(`[data-mode="${next}"]`);
  if (tab) tab.focus();
}

// ---------------------------------------------------------------------------
// Loading and rendering
// ---------------------------------------------------------------------------

async function load() {
  refresh.cancel();
  const seq = ++loadSeq;
  const asOf = state.radarAsOf;
  let result;
  try {
    result = await get("/api/radar", asOf ? { as_of: asOf } : null);
  } catch (err) {
    if (seq !== loadSeq) return;
    renderFailed(err);
    return;
  }
  if (seq !== loadSeq) return;
  let closed = [];
  if (result && result.is_now === false) {
    if (Array.isArray(result.closed)) {
      closed = result.closed;                         // the server lists the tasks closed that day
    } else {
      closed = await closedOn(asOf || result.as_of).catch(() => []);   // an older server: work it out
      if (seq !== loadSeq) return;
    }
  }
  failed = false;
  data = result || { tasks: [], counts: null };
  data.closedThatDay = closed;
  render();
  emit("radar-counts", { counts: data.counts || null, isNow: Boolean(data.is_now), asOf: data.as_of || null });
}

/**
 * Tasks closed on a past day (SPEC 2.1: for a past day, what was opened and closed that day), for a server
 * whose radar answer has no "closed" list. The as-of radar lists tasks still open at the end of the day, so
 * these are not in it. Tasks opened earlier are in the radar as of the day before with closed_on = day; tasks
 * written and closed that day are in its note. Ages count to the day, like the as-of rows.
 */
async function closedOn(day) {
  const [before, note] = await Promise.all([get("/api/radar", { as_of: addDays(day, -1) }), get(`/api/days/${day}`)]);
  const out = ((before && before.tasks) || [])
    .filter((t) => t.closed_on === day)
    .map((t) => ({ ...t, age_days: (Number(t.age_days) || 0) + 1 }));
  const sameDay = ((note && note.blocks) || []).filter((b) => b.task && b.task.closed_on === day && !out.some((t) => t.id === b.id));
  const details = await Promise.all(sameDay.map((b) => get(`/api/tasks/${enc(b.id)}`).catch(() => null)));
  for (const d of details) if (d && d.task) out.push({ ...d.task, age_days: 0 });
  return out;
}

function rerender() {
  if (data) render();
}

function renderFailed(err) {
  data = null;
  failed = true;
  countsEl.replaceChildren();
  listEl.replaceChildren(h(
    "div",
    { class: "radar-error" },
    emptyState(loadProblem("The radar", err)),
    h("button", { type: "button", class: "btn small", text: "Try again", onClick: () => load() }),
  ));
}

function renderCounts() {
  countsEl.replaceChildren();
  const c = data && data.counts;
  if (!c) return;
  countsEl.append(h("span", { class: "radar-open", text: `${c.open} open` }));
  if (c.overdue) countsEl.append(h("span", { class: "radar-late", text: `${c.overdue} overdue` }));
}

function render() {
  renderCounts();
  renderTabs();
  renderAsOf();
  const focus = captureFocus();
  const ref = data.as_of || state.today;
  const [tasks, closed] = applyPending(data.tasks || [], data.closedThatDay || []);
  const mode = radarMode();
  const out = [];
  if (!tasks.length) {
    out.push(emptyState(data.is_now === false
      ? `No open tasks on ${fmt.date(ref)}.`
      : "No open tasks. Add one above, or type [ ] in a note."));
  } else if (mode === "task") {
    out.push(outlineEl(buildOutline(tasks), ref));
  } else {
    const groups = mode === "category" ? groupByCategory(tasks, ref) : groupByDate(tasks, ref, data.is_now !== false);
    for (const g of groups) out.push(groupEl(g, ref));
  }
  if (closed.length) out.push(groupEl({ key: "closed", title: "Closed that day", tasks: closed }, ref));
  listEl.replaceChildren(...out);
  setRovingStop();
  restoreFocus(focus);
  if (flashId) {
    const row = listEl.querySelector(`.radar-row[data-id="${CSS.escape(flashId)}"]`);
    flashId = null;
    if (row) {
      row.classList.add("flash");
      revealRow(row);
    }
  }
}

/** Show local status changes until a reload confirms them (the save may still be in flight). One list per argument. */
function applyPending(...lists) {
  const now = Date.now();
  const all = lists.flat();
  for (const [id, p] of pending) {
    const t = all.find((x) => x.id === id);
    if (!t || t.status === p.status || now > p.until) pending.delete(id);
  }
  return lists.map((list) => list.map((t) => (pending.has(t.id) ? { ...t, status: pending.get(t.id).status } : t)));
}

function byName(a, b) {
  return String(a).localeCompare(String(b), undefined, { sensitivity: "base" });
}

/** SPEC 7.2 / CONTRACTS 4: Overdue, Today, Next 7 days, Later, No date; waiting tasks only under Waiting on. */
function groupByDate(tasks, ref, isNow) {
  const next7 = addDays(ref, 7);
  const b = { overdue: [], today: [], next7: [], later: [], nodate: [] };
  const waiting = new Map();
  for (const t of tasks) {
    if (t.waiting_name) {
      const key = nameKey(t.waiting_name);
      if (!waiting.has(key)) waiting.set(key, { name: t.waiting_name, personId: t.waiting_on, tasks: [] });
      waiting.get(key).tasks.push(t);
    } else if (!t.due) b.nodate.push(t);
    else if (t.due < ref) b.overdue.push(t);
    else if (t.due === ref) b.today.push(t);
    else if (t.due <= next7) b.next7.push(t);
    else b.later.push(t);
  }
  const groups = [
    { key: "overdue", title: "Overdue", tasks: b.overdue },
    { key: "today", title: isNow ? "Today" : `Due ${fmt.monthDay(ref)}`, tasks: b.today },
    { key: "next7", title: "Next 7 days", tasks: b.next7 },
    { key: "later", title: "Later", tasks: b.later },
    { key: "nodate", title: "No date", tasks: b.nodate },
  ].filter((g) => g.tasks.length);
  if (waiting.size) {
    const people = Array.from(waiting.values())
      .sort((x, y) => y.tasks.length - x.tasks.length || byName(x.name, y.name));
    groups.push({ key: "waiting", title: "Waiting on", people, tasks: people.flatMap((p) => p.tasks) });
  }
  return groups;
}

/** Grouped by vendor or topic; a task with several categories is listed under each (like Open_Tasks_CURRENT.md). */
function groupByCategory(tasks, ref) {
  const map = new Map();
  const none = [];
  for (const t of tasks) {
    const cats = (t.categories || []).map((id) => catById(id)).filter(Boolean);
    if (!cats.length) {
      none.push(t);
      continue;
    }
    for (const c of cats) {
      if (!map.has(c.id)) map.set(c.id, { key: `cat-${c.id}`, title: c.name, category: c, tasks: [] });
      map.get(c.id).tasks.push(t);
    }
  }
  const late = (g) => (g.tasks.some((t) => t.due && t.due < ref) ? 1 : 0);
  const groups = Array.from(map.values()).sort((a, b) => late(b) - late(a) || byName(a.title, b.title));
  if (none.length) groups.push({ key: "none", title: "No category", tasks: none });
  return groups;
}

// ---------------------------------------------------------------------------
// By task: one outline under the top-level tasks
// ---------------------------------------------------------------------------

/**
 * The live tasks above a task in its note, top first ({id, text, status, closed_on}; the last is its parent).
 * An older server without "ancestors" only names the parent (parent_task {id, text}); the outline still nests,
 * since a listed parent brings its own parent along.
 */
function ancestorsOf(t) {
  const list = Array.isArray(t.ancestors) ? t.ancestors : t.parent_task ? [t.parent_task] : [];
  return list.filter((a) => a && a.id != null && a.id !== t.id);
}

/** The task's outline (block positions from the highest block reached down to its own), or null when absent. */
function outlineOf(t) {
  const o = t.outline;
  return Array.isArray(o) && o.length && o.every((x) => typeof x === "number" && Number.isFinite(x)) ? o : null;
}

/** Note order of two outlines from the same subtree: element by element, a prefix first. */
function compareOutlines(a, b) {
  for (let i = 0; i < Math.min(a.length, b.length); i += 1) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  return a.length - b.length;
}

/**
 * The listed tasks (server order) as a forest of {id, task | context, children}; returns the roots, one per
 * family. Each task hangs under its parent; an ancestor that is not listed becomes a context node, so the outline
 * keeps its shape. A node ranks by its earliest task in the server's list: families come in that order, and so do
 * siblings when the server sends no outlines or two outlines tie. Otherwise siblings follow the note (a task's
 * outline starts with its ancestors' outlines, so a node's smallest outline places its whole subtree).
 */
function buildOutline(tasks) {
  const nodes = new Map();
  tasks.forEach((t, i) => nodes.set(t.id, { id: t.id, task: t, rank: i, key: outlineOf(t), parent: null, children: [] }));
  for (const t of tasks) {
    let above = null;
    for (const a of ancestorsOf(t)) {
      let n = nodes.get(a.id);
      if (!n) {
        // Not listed: placed by the first chain that names it. A listed ancestor is placed by its own chain.
        n = { id: a.id, context: a, rank: Infinity, key: null, parent: above, children: [] };
        nodes.set(a.id, n);
      }
      above = n;
    }
    nodes.get(t.id).parent = above;
  }
  // Answers that disagree could form a loop; cut it so every task is still drawn once.
  for (const n of nodes.values()) {
    const path = new Set();
    for (let p = n; p.parent; p = p.parent) {
      if (path.has(p)) {
        p.parent = null;
        break;
      }
      path.add(p);
    }
  }
  const roots = [];
  for (const n of nodes.values()) (n.parent ? n.parent.children : roots).push(n);
  const inNoteOrder = tasks.every((t) => outlineOf(t));
  const order = (a, b) => (inNoteOrder && compareOutlines(a.key, b.key)) || a.rank - b.rank;
  const settle = (n) => {
    for (const c of n.children) {
      settle(c);
      n.rank = Math.min(n.rank, c.rank);
      if (!n.task && c.key && (!n.key || compareOutlines(c.key, n.key) < 0)) n.key = c.key;
    }
    n.children = n.children.filter((c) => c.rank !== Infinity).sort(order);
  };
  roots.forEach(settle);
  return roots.filter((n) => n.rank !== Infinity).sort((a, b) => a.rank - b.rank);
}

/** The By task outline: nested lists, each item holding its row and its subtasks' list, so the level is announced. */
function outlineEl(roots, ref) {
  return h("ul", { class: "radar-list radar-outline", "aria-label": "Tasks by top-level task" }, roots.map((n) => nodeEl(n, ref)));
}

function nodeEl(n, ref) {
  return h(
    "li",
    { class: "radar-node" },
    n.task ? rowEl(n.task, ref, { outline: true }) : contextEl(n.context),
    n.children.length ? h("ul", { class: "radar-list radar-sub" }, n.children.map((c) => nodeEl(c, ref))) : null,
  );
}

/**
 * A task above listed subtasks that is not listed itself (closed; as of a past day, closed by its end): a muted
 * row with its text linking to its task page and "Done Nov 4" or "Dropped Nov 4". It has no check box, no actions,
 * no place in the Up and Down order, and data-context-id instead of data-id, so code that finds task rows never
 * matches it. An older server's ancestor has no status: then the text alone.
 */
function contextEl(a) {
  const label = { done: "Done", dropped: "Dropped" }[a.status] || "";
  return h(
    "div",
    { class: "radar-context", dataset: { contextId: a.id } },
    h("a", {
      class: "radar-context-text",
      href: `#/task/${enc(a.id)}`,
      tabindex: "-1",
      text: a.text || "Untitled task",
      onClick: () => closeNarrowRadar(),
    }),
    label ? h("span", { class: "radar-closed", text: a.closed_on ? `${label} ${fmt.monthDay(a.closed_on)}` : label }) : null,
  );
}

function countEl(n) {
  return h("span", { class: "radar-count" }, String(n), h("span", { class: "sr-only", text: n === 1 ? " task" : " tasks" }));
}

function groupEl(g, ref) {
  const titleId = `radar-group-${g.key}`;
  const title = h("h3", { class: "radar-group-title", id: titleId });
  if (g.category) {
    // The dot and the name share the category's palette class, so the name takes its --cat-fg: cat-0 to cat-9, and
    // cat-0 for a missing or out-of-range color (the rule of ui.js colorIndex, which is not exported).
    const n = Number(g.category.color);
    const cat = `cat-${Number.isInteger(n) && n >= 0 && n <= 9 ? n : 0}`;
    title.append(
      h("span", { class: `cat-dot ${cat}`, "aria-hidden": "true" }),
      h("a", { class: `radar-group-link ${cat}`, href: `#/category/${g.category.id}`, tabindex: "-1", text: g.title }),
    );
  } else {
    title.append(h("span", { text: g.title }));
  }
  title.append(countEl(g.tasks.length));
  const section = h("section", { class: ["radar-group", `is-${g.key.startsWith("cat-") ? "category" : g.key}`], "aria-labelledby": titleId }, title);
  if (g.people) {
    for (const p of g.people) {
      const person = (p.personId != null && personById(p.personId)) || resolvePerson(p.name);
      section.append(
        h(
          "div",
          { class: "radar-person" },
          person
            ? h("a", { class: "radar-person-name", href: `#/person/${person.id}`, tabindex: "-1", text: p.name })
            : h("span", { class: "radar-person-name", text: p.name }),
          countEl(p.tasks.length),
        ),
        listOf(p.tasks, ref, { inWaiting: true }),
      );
    }
  } else {
    section.append(listOf(g.tasks, ref, { groupCat: g.category ? g.category.id : null, closedGroup: g.key === "closed" }));
  }
  return section;
}

function listOf(tasks, ref, ctx) {
  return h("ul", { class: "radar-list" }, tasks.map((t) => rowEl(t, ref, ctx)));
}

/** True while the panel shows a past day's radar (As of): a snapshot, read-only for open and closed. */
function isAsOfView() {
  return Boolean(data && data.is_now === false);
}

/** Space, X or Delete on a row of the As of view: say where to change it instead. */
function asOfHint() {
  toast(`This is the radar as of ${fmt.date(data.as_of || state.radarAsOf)}. Switch to Now to check off or drop tasks.`);
}

/**
 * One task row. ctx: groupCat (the group's category, not repeated as a chip), inWaiting (no waiting chip under its
 * person), closedGroup ("Closed that day"), outline (By task: a div, since its list item also holds the subtasks'
 * list and the hover tint must cover the row alone; and no "in:" link, the parent being right above).
 */
function rowEl(t, ref, ctx) {
  const current = t.status || "open";
  const asOf = isAsOfView();
  // As of a past day each task shows as it stood at the end of that day: open in the main list, closed that
  // day under "Closed that day". A later close is only noted ("Done Nov 4"), like the mirror's day file.
  const status = asOf && !ctx.closedGroup ? "open" : current;
  const text = t.text || "Untitled task";
  const when = fmt.date(ref);
  const row = h(ctx.outline ? "div" : "li", {
    class: ["radar-row", status !== "open" && `is-${status}`, t.eff_private && "is-private", asOf && "is-asof"],
    dataset: { id: t.id },
  });
  const check = h("input", {
    type: "checkbox",
    class: "radar-check",
    tabindex: "-1",
    checked: status === "done",
    disabled: asOf,
    title: asOf ? `As of ${when}. Switch to Now to change it.` : null,
    "aria-label": asOf
      ? `${status === "open" ? "Open" : status === "done" ? "Done" : "Dropped"} at the end of ${when}: ${text}`
      : status === "open" ? `Mark done: ${text}` : `Reopen: ${text}`,
  });
  // A dropped task shows a mixed box (like the note's) and the box reopens it, as its label says.
  check.indeterminate = status === "dropped";
  if (!asOf) check.addEventListener("change", () => (status === "dropped" ? reopenTask(t) : toggleDone(t, check.checked)));

  const link = h("a", {
    class: "radar-text",
    href: blockHref(t),
    tabindex: "-1",
    "aria-describedby": asOf ? ASOF_HINT_ID : KEYS_HINT_ID,
    text,
  });
  link.addEventListener("click", (e) => {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    jumpToTask(t);
  });
  link.addEventListener("keydown", (e) => onRowKey(e, t, link));

  const meta = h("div", { class: "radar-meta" });
  const parent = ctx.outline ? null : parentLink(t);
  if (parent) meta.append(parent);
  for (const id of t.categories || []) {
    if (id === ctx.groupCat) continue;
    const c = catById(id);
    if (c) meta.append(catChip(c));
  }
  if (t.due) meta.append(dueChip(t.due, { status, asOf: ref }));
  if (t.waiting_name && !ctx.inWaiting) meta.append(waitChip(t.waiting_name));
  if (t.eff_private) meta.append(h("span", { class: "radar-private", title: "Private" }, icon("lock", { size: 12, label: "Private" })));
  if (current !== "open" && t.closed_on) {
    meta.append(h("span", {
      class: "radar-closed",
      text: `${current === "done" ? "Done" : "Dropped"} ${fmt.monthDay(t.closed_on)}`,
      title: asOf && !ctx.closedGroup ? `Still open at the end of ${when}; closed later` : null,
    }));
  }
  const age = Number(t.age_days) || 0;
  meta.append(h("span", {
    class: "radar-age",
    text: `${age}d`,
    title: `Opened ${fmt.date(t.opened_on)}${age ? `, ${plural(age, "day")} ago` : ""}`,
  }));

  const hasCats = (t.categories || []).some((id) => catById(id));
  const actions = h(
    "div",
    { class: "radar-actions" },
    actionButton("message-square-plus", "Add update", "Add update: a note on this task in today's note (U)", () => addUpdate(t)),
    actionButton("calendar", "Edit due date", "Edit due date (D)", (e) => editDue(t, e.currentTarget)),
    actionButton("user", "Edit waiting on", "Edit waiting on (W)", (e) => editWaiting(t, e.currentTarget)),
    asOf
      ? null
      : current === "open"
        ? actionButton("circle-x", "Drop", "Drop (Delete)", () => dropTask(t))
        : actionButton("rotate-ccw", "Reopen", "Reopen", () => reopenTask(t)),
    actionButton("book-open", "Open record", "Open record (O)", (e) => openRecord(t, e.currentTarget), !hasCats),
  );

  row.append(check, h("div", { class: "radar-body" }, link, meta), actions);
  return row;
}

/**
 * Text cut to about max characters (at a word break when one is near), with an ellipsis. The cut never falls
 * inside an emoji (two UTF-16 units), which would show half of it as a replacement box.
 */
function clip(text, max) {
  const s = String(text || "");
  if (s.length <= max) return s;
  const last = s.charCodeAt(max - 1);
  const cut = s.slice(0, last >= 0xd800 && last <= 0xdbff ? max - 1 : max);
  const space = cut.lastIndexOf(" ");
  return `${(space >= max * 0.6 ? cut.slice(0, space) : cut).trimEnd()}\u2026`;
}

/**
 * A subtask's parent (the task it sits under in its note), muted in the meta line: "in: <parent text>", cut to
 * about 40 characters with the whole text in its title, linking to the parent's task page. Null for other tasks.
 */
function parentLink(task) {
  const parent = task.parent_task;
  if (!parent || !parent.id) return null;
  const text = parent.text || "Untitled task";
  return h("a", {
    class: "radar-parent",
    href: `#/task/${enc(parent.id)}`,
    tabindex: "-1",
    title: text,
    text: `in: ${clip(text, PARENT_CHARS)}`,
    onClick: () => closeNarrowRadar(),
  });
}

/** Icon button for the hover bar; keyboard users reach the same actions through the row keys. */
function actionButton(name, label, title, onClick, disabled = false) {
  const b = iconButton(name, label, onClick, { small: true, title });
  b.tabIndex = -1;
  if (disabled) b.disabled = true;
  return b;
}

// ---------------------------------------------------------------------------
// Row keyboard and roving focus
// ---------------------------------------------------------------------------

function onRowKey(e, t, link) {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
  const key = e.key;
  if (key === "ArrowDown" || key === "ArrowUp" || key === "Home" || key === "End") {
    e.preventDefault();
    moveFocus(link, key);
    return;
  }
  if (key === "ContextMenu" || (key === "F10" && e.shiftKey)) {
    e.preventDefault();
    taskMenu(t, link, { asOf: isAsOfView() });
    return;
  }
  if (e.shiftKey && key !== " ") return;
  const open = (pending.has(t.id) ? pending.get(t.id).status : t.status || "open") === "open";
  const asOf = isAsOfView();
  const actions = {
    " ": () => (asOf ? asOfHint() : toggleDone(t, open)),
    x: () => (asOf ? asOfHint() : toggleDone(t, open)),
    u: () => addUpdate(t),
    d: () => editDue(t, link),
    w: () => editWaiting(t, link),
    o: () => openRecord(t, link),
    Delete: () => (asOf ? asOfHint() : open ? dropTask(t) : null),
    ".": () => taskMenu(t, link, { asOf }),
  };
  const fn = actions[key.length === 1 ? key.toLowerCase() : key];
  if (!fn) return;
  e.preventDefault();
  fn();
}

function rowLinks() {
  return Array.from(listEl.querySelectorAll(".radar-text"));
}

function moveFocus(from, key) {
  const links = rowLinks();
  if (!links.length) return;
  const i = links.indexOf(from);
  let j = i;
  if (key === "ArrowDown") j = Math.min(links.length - 1, i + 1);
  else if (key === "ArrowUp") j = Math.max(0, i - 1);
  else if (key === "Home") j = 0;
  else j = links.length - 1;
  focusLink(links[j]);
  // Home shows the top of the list as well: the first group's title, or a closed task above the first row.
  if (key === "Home") root.scrollTop = 0;
}

function focusLink(link) {
  if (!link) return;
  setActiveLink(link);
  link.focus({ preventScroll: true });
  revealRow(link.closest(".radar-row"));
}

/**
 * Scroll a row into view at the panel's nearest edge, as scrollIntoView does, but never under the sticky header:
 * #radar scrolls with .radar-top stuck over its top (taller with the Now / As of row, or when the controls wrap),
 * so a row brought in from above would land behind it. Measured each time rather than kept in scroll-padding-top,
 * which would also scroll the list whenever focus goes to the header's own controls (the add input, the tabs).
 */
function revealRow(row) {
  row.scrollIntoView({ block: "nearest" });
  const covered = topEl ? topEl.getBoundingClientRect().bottom - row.getBoundingClientRect().top : 0;
  if (covered > 0) root.scrollTop -= covered;
}

function setActiveLink(link) {
  for (const a of listEl.querySelectorAll('.radar-text[tabindex="0"]')) if (a !== link) a.tabIndex = -1;
  link.tabIndex = 0;
  activeId = link.closest(".radar-row").dataset.id;
}

/** Exactly one row link is a Tab stop: the last active task, else the first. */
function setRovingStop() {
  const links = rowLinks();
  if (!links.length) return;
  const target = links.find((a) => a.closest(".radar-row").dataset.id === activeId) || links[0];
  setActiveLink(target);
}

function rowIdOf(link) {
  return link.closest(".radar-row").dataset.id;
}

function captureFocus() {
  const active = document.activeElement;
  if (!active || !listEl.contains(active)) return null;
  const row = active.closest(".radar-row");
  const link = row ? row.querySelector(".radar-text") : null;
  const links = rowLinks();
  let index = link ? links.indexOf(link) : 0;
  // A context row's link (By task, after a click) is in no task row: keep it, else the task row below it.
  const context = row ? null : active.closest(".radar-context");
  if (context) {
    const below = links.findIndex((a) => context.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING);
    index = below < 0 ? links.length - 1 : below;
  }
  const next = links[link ? index + 1 : index];
  return { id: row ? row.dataset.id : null, next: next ? rowIdOf(next) : null, context: context ? context.dataset.contextId : null, index };
}

/**
 * After a reload keep focus on the same task, or on the row that took its place: the row that was below it (By task
 * moves a whole family when the task that ranked it closes, and the row below moves with it), else the same index.
 * By category lists a task under each of its categories: of a task's rows, the one nearest the old place (the earlier
 * one on a tie), so focus stays in the group it was in.
 */
function restoreFocus(info) {
  if (!info) return;
  if (info.context) {
    const same = listEl.querySelector(`.radar-context[data-context-id="${CSS.escape(info.context)}"] .radar-context-text`);
    if (same) {
      same.focus({ preventScroll: true });
      return;
    }
  }
  const links = rowLinks();
  if (!links.length) {
    if (addInput) addInput.focus({ preventScroll: true });
    return;
  }
  const find = (id) => {
    let best = -1;
    if (id != null) {
      links.forEach((a, i) => {
        if (rowIdOf(a) === id && (best < 0 || Math.abs(i - info.index) < Math.abs(best - info.index))) best = i;
      });
    }
    return best < 0 ? null : links[best];
  };
  focusLink(find(info.id) || find(info.next) || links[clamp(info.index, 0, links.length - 1)]);
}

// ---------------------------------------------------------------------------
// Row actions (panel side)
// ---------------------------------------------------------------------------

function markRows(id, status) {
  for (const row of listEl.querySelectorAll(`.radar-row[data-id="${CSS.escape(id)}"]`)) {
    row.classList.toggle("is-done", status === "done");
    row.classList.toggle("is-dropped", status === "dropped");
    const box = row.querySelector(".radar-check");
    if (box) box.checked = status === "done";
  }
}

async function toggleDone(t, done) {
  const status = done ? "done" : "open";
  pending.set(t.id, { status, until: Date.now() + PENDING_MS });
  markRows(t.id, status);
  const ok = await setTaskStatus(t, status);
  if (!ok) {
    pending.delete(t.id);
    rerender();
    return;
  }
  if (done) toast("Task marked done.", { actions: [{ label: "Undo", onClick: () => reopenTask(t) }] });
}

async function dropTask(t) {
  pending.set(t.id, { status: "dropped", until: Date.now() + PENDING_MS });
  markRows(t.id, "dropped");
  const ok = await setTaskStatus(t, "dropped");
  if (!ok) {
    pending.delete(t.id);
    rerender();
    return;
  }
  toast("Task dropped.", { actions: [{ label: "Undo", onClick: () => reopenTask(t) }] });
}

async function reopenTask(t) {
  pending.set(t.id, { status: "open", until: Date.now() + PENDING_MS });
  markRows(t.id, "open");
  const ok = await setTaskStatus(t, "open");
  if (!ok) {
    pending.delete(t.id);
    rerender();
  }
  return ok;
}

async function onQuickAdd(e) {
  e.preventDefault();
  const text = addInput.value.trim();
  if (!text || adding) return;
  adding = true;
  // Cleared at once, so the next task can be typed while this one saves; on failure the text comes back
  // in front of anything typed since (never dropped).
  addInput.value = "";
  addInput.dispatchEvent(new Event("input", { bubbles: true }));
  let block = null;
  try {
    block = await post("/api/tasks/quick", { text });
  } catch (err) {
    report(err);
  } finally {
    adding = false;
  }
  if (!block) {
    const typed = addInput.value;
    addInput.value = typed ? `${text} ${typed}` : text;
    addInput.dispatchEvent(new Event("input", { bubbles: true }));
    if (document.activeElement === addInput) addInput.setSelectionRange(addInput.value.length, addInput.value.length);
    return;
  }
  flashId = block.id;
  const day = block.day || state.today;
  emit("day-remote-changed", { date: day });
  emit("tasks-changed");
  if (!(state.currentEditor && state.currentDay === day)) {
    toast("Task added to today's note.", {
      kind: "success",
      actions: [{ label: "Show", onClick: () => showBlock(day, block.id) }],
    });
  }
}

// ---------------------------------------------------------------------------
// Task actions (shared with views/task.js)
// ---------------------------------------------------------------------------

/** Link to a task's block in its note: #/day/<day>?focus=<id> (day.js focuses and highlights it). */
export function blockHref(task) {
  return `#/day/${task.day}?focus=${enc(task.id)}`;
}

function report(err) {
  if (err && err.name === "ApiError") return;   // api.js already showed the error
  console.error(err);
  toast("Could not change the task. Try again.", { kind: "error" });
}

function closeNarrowRadar() {
  const app = document.getElementById("app");
  if (app && app.classList.contains("radar-open")) toggleRadar(false);
}

/** Focus a block in the note: in place when the day is on screen, else by navigating there. */
function showBlock(day, id) {
  if (state.currentEditor && state.currentDay === day) emit("day-remote-changed", { date: day, focus: id });
  else navigate(`#/day/${day}?focus=${enc(id)}`);
  closeNarrowRadar();
}

/** Jump to the task's block and highlight it. */
export function jumpToTask(task) {
  const editor = state.currentEditor;
  if (editor && state.currentDay === task.day && typeof editor.hasBlock === "function" && editor.hasBlock(task.id)) {
    editor.focusBlock(task.id, { highlight: true });
    closeNarrowRadar();
    return;
  }
  showBlock(task.day, task.id);
}

/**
 * Set a task's status (open, done, dropped). Through the editor when it holds the block (so the note
 * and the panel agree), else POST /api/tasks/<id>/status and "day-remote-changed". Resolves true on success.
 */
export async function setTaskStatus(task, status) {
  const editor = state.currentEditor;
  try {
    if (editor && typeof editor.hasBlock === "function" && editor.hasBlock(task.id)) {
      // Both resolve false when the note could not be saved (the editor shows a banner and keeps retrying).
      let saved = await editor.setTaskStatus(task.id, status);
      if (saved !== false && typeof editor.flush === "function") saved = await editor.flush();
      if (saved === false) {
        emit("tasks-changed");   // show the server's state until the editor's retry lands
        return false;
      }
    } else {
      await post(`/api/tasks/${enc(task.id)}/status`, { status });
      remoteChanged(task.day);
    }
  } catch (err) {
    report(err);
    emit("tasks-changed");
    return false;
  }
  emit("tasks-changed");
  return true;
}

/** The server rewrites the body (due or wait token): send local edits first, then refetch the day. */
async function setTaskField(task, field, value) {
  const editor = state.currentEditor;
  try {
    if (editor && typeof editor.hasBlock === "function" && editor.hasBlock(task.id) && typeof editor.flush === "function") {
      await editor.flush();
    }
    if (field === "due") await post(`/api/tasks/${enc(task.id)}/due`, { due: value || null });
    else await post(`/api/tasks/${enc(task.id)}/waiting`, { name: value || null });
  } catch (err) {
    report(err);
    return false;
  }
  remoteChanged(task.day);
  emit("tasks-changed");
  return true;
}

/**
 * The server changed a task's block: its day refetches, and so does the day on screen when it is another
 * one, since its update blocks show the task's state in their "re:" pill (SPEC 7.2).
 */
function remoteChanged(day) {
  emit("day-remote-changed", { date: day });
  if (state.currentEditor && state.currentDay && state.currentDay !== day) emit("day-remote-changed", { date: state.currentDay });
}

/** Date picker for the due date (Clear removes it). */
export function editDue(task, anchor) {
  return datePicker(anchor, {
    value: task.due || null,
    allowClear: true,
    label: "Due date",
    placement: "bottom-end",
    onPick: (iso) => {
      if ((iso || null) !== (task.due || null)) setTaskField(task, "due", iso || null);
    },
  });
}

/** People picker for waiting on (search name, role, org; inactive last; create a person; clear). */
export function editWaiting(task, anchor) {
  return pickPerson(anchor, {
    current: task.waiting_name || null,
    onPick: (name) => {
      if (nameKey(name || "") !== nameKey(task.waiting_name || "")) setTaskField(task, "wait", name || null);
    },
  });
}

const updating = new Set();   // task ids with an Update request in flight (a double-click adds one update)

/** Update: a new top-level bullet in today's note linked to the task; then focus it there. */
export async function addUpdate(task) {
  if (updating.has(task.id)) return null;
  updating.add(task.id);
  let block;
  try {
    block = await post(`/api/tasks/${enc(task.id)}/update`, {});
  } catch (err) {
    report(err);
    return null;
  } finally {
    updating.delete(task.id);
  }
  emit("tasks-changed");
  showBlock(block.day || state.today, block.id);
  return block;
}

/** Open the category record; a task with several categories gets a short menu. */
export function openRecord(task, anchor) {
  const cats = (task.categories || []).map((id) => catById(id)).filter(Boolean);
  if (!cats.length) {
    toast("This task has no vendor or topic. Add an @ tag to it in the note.");
    return null;
  }
  if (cats.length === 1 || !anchor) {
    navigate(`#/category/${cats[0].id}`);
    return null;
  }
  return menu(anchor, cats.map((c) => ({ label: c.name, onSelect: () => navigate(`#/category/${c.id}`) })), { label: "Open record" });
}

/** Every action for one task in a menu (keyboard: period or the context menu key on a row). */
export function taskMenu(task, anchor, { asOf = false } = {}) {
  const status = pending.has(task.id) ? pending.get(task.id).status : task.status || "open";
  const open = status === "open" && !asOf;
  const hasCats = (task.categories || []).some((id) => catById(id));
  // As of a past day the radar is a snapshot: no Mark done, Reopen, or Drop from it (Now has them).
  return menu(anchor, [
    asOf
      ? null
      : open
        ? { label: "Mark done", icon: "check", hint: "Space", onSelect: () => toggleDone(task, true) }
        : { label: "Reopen", icon: "rotate-ccw", onSelect: () => reopenTask(task) },
    { label: "Add update", icon: "message-square-plus", hint: "U", onSelect: () => addUpdate(task) },
    { label: "Edit due date", icon: "calendar", hint: "D", onSelect: () => editDue(task, anchor) },
    { label: "Edit waiting on", icon: "user", hint: "W", onSelect: () => editWaiting(task, anchor) },
    open ? { label: "Drop", icon: "circle-x", hint: "Delete", danger: true, onSelect: () => dropTask(task) } : null,
    { separator: true },
    { label: "Open record", icon: "book-open", hint: "O", disabled: !hasCats, onSelect: () => openRecord(task, anchor) },
    { label: "Task details", icon: "list-checks", onSelect: () => navigate(`#/task/${enc(task.id)}`) },
    { label: "Jump to note", icon: "corner-down-right", hint: "Enter", onSelect: () => jumpToTask(task) },
  ], { label: "Task actions" });
}

// ---------------------------------------------------------------------------
// People picker
// ---------------------------------------------------------------------------

let pickerSeq = 0;

function validName(name) {
  return name.length > 0 && name.length <= 120 && !/[[\]\n\r]/.test(name);
}

function matchPeople(q) {
  const people = state.people.slice();
  if (!q) return people.sort((a, b) => (a.active === false) - (b.active === false) || byName(a.name, b.name));
  const k = q.toLowerCase();
  const scored = [];
  for (const p of people) {
    const name = String(p.name || "").toLowerCase();
    let s = -1;
    if (name.startsWith(k)) s = 0;
    else if (name.split(/\s+/).some((w) => w.startsWith(k))) s = 1;
    else if (name.includes(k)) s = 2;
    else if ([p.role, p.org].some((x) => x && String(x).toLowerCase().includes(k))) s = 3;
    if (s >= 0) scored.push([s + (p.active === false ? 10 : 0), p]);
  }
  scored.sort((a, b) => a[0] - b[0] || byName(a[1].name, b[1].name));
  return scored.map(([, p]) => p);
}

function pickPerson(anchor, { current: currentName, onPick }) {
  const listId = `people-pick-${(pickerSeq += 1)}`;
  const input = h("input", {
    class: "input people-search",
    type: "text",
    placeholder: "Search people",
    role: "combobox",
    "aria-label": "Waiting on",
    "aria-expanded": "true",
    "aria-controls": listId,
    "aria-autocomplete": "list",
    autocomplete: "off",
    spellcheck: "false",
  });
  const list = h("ul", { class: "people-list", id: listId, role: "listbox", "aria-label": "People" });
  const parts = [h("div", { class: "popover-head" }, h("span", { class: "popover-title", text: "Waiting on" })), input, list];
  if (currentName) {
    parts.push(h("div", { class: "popover-foot" }, h("button", {
      type: "button",
      class: "btn small ghost",
      text: `Clear ${currentName}`,
      onClick: () => finish(null),
    })));
  }
  const pop = popover(anchor, parts, { label: "Waiting on", className: "people-pop", focus: false, placement: "bottom-end" });
  if (pop.closed) return pop;

  let options = [];
  let active = 0;

  function renderList() {
    const q = input.value.trim();
    options = matchPeople(q).slice(0, 8).map((p) => ({ type: "person", name: p.name, person: p }));
    if (!options.length && q && validName(q)) options.push({ type: "create", name: q });
    active = options.length ? clamp(active, 0, options.length - 1) : 0;
    list.replaceChildren(...options.map((o, i) => optionEl(o, i)));
    if (!options.length) list.append(h("li", { class: "people-empty", text: "No people match." }));
    if (options.length) input.setAttribute("aria-activedescendant", `${listId}-${active}`);
    else input.removeAttribute("aria-activedescendant");
    const el = list.children[active];
    if (el && options.length) el.scrollIntoView({ block: "nearest" });
  }

  function optionEl(o, i) {
    const li = h("li", {
      id: `${listId}-${i}`,
      role: "option",
      class: ["people-option", i === active && "active", o.person && o.person.active === false && "inactive", o.type === "create" && "create"],
      "aria-selected": i === active ? "true" : "false",
    });
    if (o.type === "create") {
      li.append(icon("user-plus", { size: 14 }), h("span", { class: "people-option-name", text: `Create person ${o.name}` }));
    } else {
      const sub = [o.person.role, o.person.org].filter(Boolean).join(", ");
      li.append(h(
        "span",
        { class: "people-option-main" },
        h("span", { class: "people-option-name", text: o.name }),
        sub ? h("span", { class: "people-option-sub", text: sub }) : null,
      ));
      if (o.person.active === false) li.append(h("span", { class: "people-option-tag", text: "Inactive" }));
    }
    li.addEventListener("mousedown", (e) => e.preventDefault());
    li.addEventListener("click", () => choose(i));
    return li;
  }

  async function choose(i) {
    const o = options[i];
    if (!o) return;
    if (o.type === "create") {
      pop.close({ reason: "select" });
      try {
        await post("/api/people", { name: o.name }, { quiet: true });
      } catch (err) {
        if (!(err && err.status === 409)) {
          toast((err && err.message) || "Could not add the person.", { kind: "error" });
          return;
        }
      }
      try {
        await refreshPeople();
      } catch {
        // the name still works as a waiting-on value
      }
      onPick(o.name);
      return;
    }
    finish(o.name);
  }

  function finish(name) {
    pop.close({ reason: "select" });
    onPick(name);
  }

  input.addEventListener("input", () => {
    active = 0;
    renderList();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!options.length) return;
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      renderList();
    } else if (e.key === "Enter") {
      e.preventDefault();
      choose(active);
    }
  });
  renderList();
  input.focus({ preventScroll: true });
  pop.reposition();
  return pop;
}
