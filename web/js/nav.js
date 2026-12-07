// nav.js: the left navigation.
//
// Today, History, Library, People, Recap, Search; pinned categories; Settings; a More menu
// (Help and shortcuts, Quit); collapse to icons (setting nav_collapsed; under 760 px always icons,
// not saved); and the global sync
// indicator (dot plus a short label; click lists the last 20 sync events), shown only while a
// Vendors folder is set up (state.sources), so a new install never reads Dry run.
// While the server does not answer (api.js connection), "Not running" stands in place of the sync
// line; this module emits "connection-lost" and "connection-restored" for api.js.

import { h, fmt, plural } from "./util.js";
import { icon, iconButton, menu, popover, modal, dot, syncLabel, kbd, emptyState } from "./ui.js";
import { state, on, emit, saveSetting, refreshSync, sourceSetUp } from "./state.js";
import { get, post, stopRequests, onOtherCopy, onConnection, connection } from "./api.js";
import { current, onRouteChange, stop as stopRouter } from "./router.js";

const ITEMS = [
  { key: "today", label: "Today", icon: "sun", href: "#/today", hint: "Alt+Home" },
  { key: "history", label: "History", icon: "history", href: "#/history" },
  { key: "library", label: "Library", icon: "library", href: "#/library/vendors" },
  { key: "people", label: "People", icon: "users", href: "#/people" },
  { key: "recap", label: "Recap", icon: "clipboard-list", href: "#/recap" },
  { key: "search", label: "Search", icon: "search", href: "#/search", hint: "Ctrl+F" },
];

const SYNC_POLL_MS = 30000;
const NOT_RUNNING_TITLE = "SAM Daybook is not running. Your notes save when it is back.";
// Under 760 CSS px (a 1440 px window at 200 percent zoom is 720) the sidebar shows icons only, so the page keeps its
// width (WCAG 1.4.10, reflow). That is never saved: nav_collapsed is the choice for wider windows and comes back with
// them.
const NAV_NARROW = window.matchMedia("(max-width: 759px)");

let navEl = null;
let pinnedGroup = null;
let syncButton = null;
let connLine = null;        // "Not running" while the server does not answer
let collapseButton = null;
let pollTimer = null;
let afterSaveTimer = null;
let narrowOpen = false;     // the sidebar opened by hand while the window is narrow (not saved either)

/**
 * The Skip to page link, first in the body (index.html): Enter moves focus past the nav into the page (WCAG 2.4.1).
 * Its href is not followed, since the hash is the route.
 */
function mountSkipLink() {
  const link = document.querySelector(".skip-link");
  if (!link) return;
  link.hidden = false;
  link.addEventListener("click", (e) => {
    e.preventDefault();
    const main = document.getElementById("main");
    if (main) main.focus({ preventScroll: true });
  });
}

/** Build the nav inside el (the <nav id="nav"> element). */
export function mountNav(el) {
  navEl = el;
  mountSkipLink();
  const brand = h(
    "a",
    { class: "nav-brand", href: "#/today", "aria-label": "SAM Daybook, go to Today" },
    h("span", { class: "brand-mark" }, icon("notebook", { size: 15 })),
    h("span", { class: "nav-brand-text", text: "SAM Daybook" }),
  );
  collapseButton = h("button", {
    type: "button",
    class: "icon-btn nav-collapse",
    onClick: toggleNav,
  });

  const main = h("div", { class: "nav-group" });
  for (const item of ITEMS) main.append(navLink(item));
  pinnedGroup = h("div", { class: "nav-group nav-pinned", role: "group", "aria-label": "Pinned" });

  syncButton = h("button", {
    type: "button",
    class: "nav-sync",
    "aria-haspopup": "dialog",
    onClick: () => openSyncEvents(syncButton),
  });
  connLine = h(
    "div",
    { class: "nav-conn", role: "status", title: NOT_RUNNING_TITLE, hidden: true },
    h("span", { class: "dot error", "aria-hidden": "true" }),
    h("span", { class: "nav-conn-text", text: "Not running" }),
  );
  const more = iconButton("more-horizontal", "More", (e) => openMoreMenu(e.currentTarget));
  more.setAttribute("aria-haspopup", "menu");

  el.replaceChildren(
    h("div", { class: "nav-head" }, brand, collapseButton),
    h("div", { class: "nav-body" }, main, pinnedGroup),
    h(
      "div",
      { class: "nav-foot" },
      navLink({ key: "settings", label: "Settings", icon: "settings", href: "#/settings" }),
      h("div", { class: "nav-foot-row" }, connLine, syncButton, more),
    ),
  );

  setNavCollapsed(shownCollapsed(), false);
  NAV_NARROW.addEventListener("change", () => {
    narrowOpen = false;
    setNavCollapsed(shownCollapsed(), false);
  });
  renderPinned();
  renderSync();
  updateActive();

  on("categories-changed", renderPinned);
  on("sync-changed", renderSync);
  on("sources-changed", renderSync);
  on("connection-lost", renderSync);
  on("connection-restored", () => {
    renderSync();
    if (!state.stopped) refreshSync().catch(() => {});   // the sync line comes back with fresh counts
  });
  on("today-changed", updateActive);
  on("settings-changed", ({ key } = {}) => {
    if (!key || key === "nav_collapsed") setNavCollapsed(shownCollapsed(), false);
  });
  on("day-saved", scheduleSyncRefresh);
  on("app-stopped", () => {
    clearInterval(pollTimer);
    clearTimeout(afterSaveTimer);
  });
  onRouteChange(updateActive);

  refreshSync().catch(() => {});
  pollTimer = setInterval(() => {
    if (!document.hidden && !state.stopped && connection.up) refreshSync().catch(() => {});
  }, SYNC_POLL_MS);
}

function navLink(item) {
  return h(
    "a",
    {
      class: "nav-item",
      href: item.href,
      dataset: { nav: item.key },
      "aria-label": item.label,
      title: item.hint ? `${item.label} (${item.hint})` : null,
    },
    icon(item.icon),
    h("span", { class: "nav-label", text: item.label }),
  );
}

function isCollapsed() {
  return document.getElementById("app").classList.contains("nav-collapsed");
}

/** The sidebar as it should show: icons under 760 px unless opened there by hand, else the saved nav_collapsed. */
function shownCollapsed() {
  return NAV_NARROW.matches ? !narrowOpen : Boolean(state.settings.nav_collapsed);
}

/** The sidebar button and the More menu item: collapse or expand. Under 760 px it holds until the window widens. */
function toggleNav() {
  if (NAV_NARROW.matches) narrowOpen = isCollapsed();
  setNavCollapsed(!isCollapsed(), true);
}

/**
 * Collapse the nav to icons (56 px) or expand it; save=true stores setting nav_collapsed, except under 760 px, where
 * the sidebar is icons on its own and nothing is saved. The button is a toggle with one name, Collapse sidebar, and
 * aria-pressed for its state at every width (a name that followed the state too read "Expand sidebar, pressed"); its
 * icon shows which way it goes.
 */
export function setNavCollapsed(collapsed, save) {
  const app = document.getElementById("app");
  app.classList.toggle("nav-collapsed", collapsed);
  if (collapseButton) {
    collapseButton.replaceChildren(icon(collapsed ? "panel-left-open" : "panel-left-close"));
    collapseButton.setAttribute("aria-label", "Collapse sidebar");
    collapseButton.title = "Collapse sidebar";
    collapseButton.setAttribute("aria-pressed", collapsed ? "true" : "false");
  }
  for (const a of navEl ? navEl.querySelectorAll(".nav-item") : []) {
    const item = ITEMS.find((i) => i.key === a.dataset.nav);
    const label = a.getAttribute("aria-label") || "";
    const title = item && item.hint ? `${label} (${item.hint})` : collapsed ? label : "";
    if (title) a.title = title;
    else a.removeAttribute("title");
  }
  const saved = Boolean(state.settings.nav_collapsed);
  if (save && !NAV_NARROW.matches && saved !== collapsed) saveSetting("nav_collapsed", collapsed);
}

function renderPinned() {
  if (!pinnedGroup) return;
  const pinned = state.categories
    .filter((c) => c.pinned && !c.hidden)
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
  pinnedGroup.replaceChildren();
  pinnedGroup.hidden = pinned.length === 0;
  if (!pinned.length) return;
  pinnedGroup.append(h("div", { class: "nav-group-title", text: "Pinned" }));
  for (const c of pinned) {
    pinnedGroup.append(h(
      "a",
      {
        class: "nav-item nav-cat",
        href: `#/category/${c.id}`,
        dataset: { categoryId: c.id },
        "aria-label": c.name,
        title: isCollapsed() ? c.name : null,
      },
      h("span", { class: `cat-dot cat-${Number(c.color) || 0}`, "aria-hidden": "true" }),
      h("span", { class: "nav-label", text: c.name }),
    ));
  }
  updateActive();
}

/** Mark the sidebar item for the page shown (aria-current). A day is Today, History (days before today), or neither. */
function updateActive() {
  if (!navEl) return;
  const { name, params } = current();
  let key = name;
  if (name === "day") key = params.date === state.today ? "today" : params.date < state.today ? "history" : null;
  if (name === "today") key = "today";
  if (name === "person") key = "people";
  if (name === "task") key = null;
  const catId = name === "category" ? String(params.id) : null;
  if (name === "category") key = state.categories.some((c) => String(c.id) === catId && c.pinned && !c.hidden) ? null : "library";
  for (const a of navEl.querySelectorAll(".nav-item")) {
    const active = a.dataset.categoryId ? a.dataset.categoryId === catId : a.dataset.nav === key;
    if (active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

// ---------------------------------------------------------------------------
// Sync indicator
// ---------------------------------------------------------------------------

function countStatuses(sync) {
  const counts = {};
  if (sync && sync.counts && typeof sync.counts === "object") {
    for (const [k, v] of Object.entries(sync.counts)) counts[k] = Number(v) || 0;
  } else if (sync && Array.isArray(sync.vendors)) {
    for (const v of sync.vendors) counts[v.status] = (counts[v.status] || 0) + 1;
  } else {
    return null;
  }
  const sum = (pred) => Object.entries(counts).filter(([k]) => pred(k)).reduce((n, [, v]) => n + v, 0);
  return {
    paused: sum((k) => k.startsWith("paused")),
    errors: sum((k) => k === "error" || k === "errors" || k === "folder_missing"),
    pending: sum((k) => k === "pending"),
  };
}

/**
 * Global sync summary for the indicator: {status: ok | pending | paused | error | off, label, detail}.
 * Reads mode plus counts (or vendors) from /api/sync/status; falls back to the bootstrap "global" value.
 */
export function syncSummary(sync) {
  const s = sync || {};
  const mode = s.mode || "live";
  const modeLabel = mode === "dry_run" ? "Dry run" : mode === "off" ? "Sync off" : "Sync live";
  if (mode === "off") return { status: "off", label: "Sync off", detail: "Vendor folder sync is off." };
  let counts = countStatuses(s);
  if (!counts) {
    const g = s.global && typeof s.global === "object" ? s.global : { status: s.global };
    counts = {
      paused: Number(g.paused) || (String(g.status || "").startsWith("paused") ? 1 : 0),
      errors: Number(g.errors) || (g.status === "error" ? 1 : 0),
      pending: g.status === "pending" ? 1 : 0,
      approximate: !g.paused && !g.errors,
    };
  }
  const parts = [];
  if (counts.errors) parts.push(counts.approximate ? "Sync error" : plural(counts.errors, "error"));
  if (counts.paused) parts.push(counts.approximate ? "Paused" : `${counts.paused} paused`);
  if (parts.length) {
    return {
      status: counts.errors ? "error" : "paused",
      label: parts.join(", "),
      detail: `${modeLabel}. Some vendors need attention.`,
    };
  }
  if (mode === "dry_run") {
    return { status: "pending", label: "Dry run", detail: "Vendor notes files: Dry run. Nothing is written until you turn on live sync in Settings." };
  }
  if (counts.pending) return { status: "pending", label: "Syncing", detail: "Sync live. Writes are queued." };
  return { status: "ok", label: "Sync live", detail: "Sync live. Vendor notes files are current." };
}

function renderSync() {
  if (!syncButton) return;
  // While the server does not answer, "Not running" stands in its place (the counts would be old).
  connLine.hidden = connection.up;
  syncButton.hidden = !sourceSetUp("vendors") || !connection.up;   // no Vendors folder: nothing to report on
  const summary = syncSummary(state.sync);
  const dotEl = dot(summary.status === "error" ? "error" : summary.status === "paused" ? "paused" : summary.status, {
    label: summary.label,
  });
  dotEl.removeAttribute("role");
  dotEl.removeAttribute("aria-label");
  dotEl.removeAttribute("title");
  dotEl.setAttribute("aria-hidden", "true");
  syncButton.replaceChildren(dotEl, h("span", { class: "nav-label", text: summary.label }));
  syncButton.setAttribute("aria-label", `${summary.label}. Show recent sync events`);
  syncButton.title = summary.detail;
}

function scheduleSyncRefresh() {
  clearTimeout(afterSaveTimer);
  afterSaveTimer = setTimeout(() => {
    if (!state.stopped) refreshSync().catch(() => {});
  }, 12000);
}

const RESULT_LABELS = {
  created: "Created",
  written: "Written",
  write: "Written",
  identical: "No change",
  edited: "Paused: edited outside the app",
  exists: "Paused: file already exists",
  conflict: "Paused: conflict copy",
  missing: "Folder missing",
  locked: "File locked, will retry",
  unreachable: "Folder unreachable",
  error: "Error",
  planned: "Planned",
  plan: "Planned",
  skip: "Skipped",
  skipped: "Skipped",
  empty: "Nothing to write yet",
  off: "Sync off",
  paused: "Paused",
};

const RESULT_DOTS = {
  created: "ok", written: "ok", write: "ok", identical: "ok",
  edited: "paused", exists: "paused", conflict: "paused", paused: "paused",
  missing: "error", locked: "error", unreachable: "error", error: "error",
  planned: "planned", plan: "planned", skip: "off", skipped: "off", empty: "off", off: "off",
};

function eventResult(ev) {
  const key = String(ev.result || ev.action || "").toLowerCase();
  return { label: RESULT_LABELS[key] || syncLabel(key || "none"), dot: RESULT_DOTS[key] || "off" };
}

function eventTime(at) {
  if (!at) return "";
  return String(at).slice(0, 10) === state.today ? fmt.time(at) : fmt.monthDay(at);
}

async function openSyncEvents(anchor) {
  const list = h("ul", { class: "sync-events", "aria-label": "Recent sync events" });
  const summaryLine = h("div", { class: "sync-summary" });
  const modeBadge = h("span", { class: "badge" });
  const content = h(
    "div",
    {},
    h("div", { class: "popover-head" }, h("span", { class: "popover-title", text: "Sync" }), h("span", { class: "spacer" }), modeBadge),
    summaryLine,
    list,
    h("div", { class: "popover-foot" }, h("a", { class: "btn small", href: "#/settings", text: "Sync settings" })),
  );
  const pop = popover(anchor, content, { placement: "top-start", className: "sync-pop", label: "Sync events" });
  if (pop.closed) return;
  content.querySelector(".popover-foot a").addEventListener("click", () => pop.close());

  const fill = () => {
    const s = state.sync || {};
    const summary = syncSummary(s);
    modeBadge.textContent = s.mode === "dry_run" ? "Dry run" : s.mode === "off" ? "Off" : "Live";
    modeBadge.className = `badge${s.mode === "live" || !s.mode ? " accent" : ""}`;
    summaryLine.textContent = summary.detail;
    const events = Array.isArray(s.events) ? s.events.slice(0, 20) : null;
    list.replaceChildren();
    if (!events) {
      list.append(h("li", {}, emptyState("Loading sync events.")));
    } else if (!events.length) {
      list.append(h("li", {}, emptyState("No sync events yet.")));
    } else {
      for (const ev of events) {
        const result = eventResult(ev);
        list.append(h(
          "li",
          { class: "sync-event", title: [ev.path, ev.detail].filter(Boolean).join("\n") || null },
          h("span", { class: "sync-event-time", text: eventTime(ev.at), title: fmt.dateTime(ev.at) }),
          h("span", { class: "sync-event-name", text: ev.name || "Unknown vendor" }),
          h("span", { class: "sync-event-result" }, dot(result.dot, { label: result.label }), h("span", { text: result.label })),
        ));
      }
    }
    pop.reposition();
  };
  fill();
  try {
    await refreshSync();
    if (!pop.closed) fill();
  } catch {
    if (!pop.closed) {
      list.replaceChildren(h("li", {}, emptyState("Could not load sync events.")));
      pop.reposition();
    }
  }
}

// ---------------------------------------------------------------------------
// More menu, Help and shortcuts, Quit
// ---------------------------------------------------------------------------

function openMoreMenu(anchor) {
  menu(anchor, [
    { label: "Command palette", icon: "command", hint: "Ctrl+K", onSelect: () => emit("palette-open") },
    { label: "Help and shortcuts", icon: "info", onSelect: showHelp },
    { label: isCollapsed() ? "Expand sidebar" : "Collapse sidebar", icon: isCollapsed() ? "panel-left-open" : "panel-left-close", onSelect: toggleNav },
    { separator: true },
    { label: "Quit SAM Daybook", icon: "power", onSelect: quitApp },
  ], { placement: "top-start", label: "More" });
}

// The tables of Help and shortcuts, in order: the GET /api/help field and its heading.
const HELP_TABLES = [
  ["typing", "Typing"],
  ["note_keys", "Keys in a note"],
  ["app_keys", "Keys anywhere"],
  ["radar_keys", "Keys on the Radar"],
];

let helpSeq = 0;

/**
 * Help and shortcuts (More menu): what to type in a note, the keys in a note, anywhere and on the Radar, then how
 * Claude reads the notes. It all comes from GET /api/help (daybook/help_text.py, whose rows HOW_TO_USE.md in the
 * folder Claude reads shows too). The dialog opens at once and fills in when the answer comes; its Close bar stays in
 * view while the help scrolls.
 */
export async function showHelp() {
  const body = h("div", { class: "help" }, emptyState("Loading help."));
  modal({ title: "Help and shortcuts", body, className: "modal-help", actions: [{ label: "Close", primary: true }] });
  let help;
  try {
    help = await get("/api/help");
  } catch (err) {
    body.replaceChildren(emptyState(connection.up
      ? `Help could not load: ${err.message}`
      : "SAM Daybook is not running. Start it, then open Help and shortcuts again."));
    return;
  }
  const seq = (helpSeq += 1);
  body.replaceChildren(
    ...HELP_TABLES.map(([key, title]) => helpTable(`help-${seq}-${key}`, key, title, help[key])),
    helpSection(`help-${seq}-claude`, "claude", "Claude",
      [help.without_claude, ...(help.claude || [])].filter(Boolean).map((line) => h("p", { text: line }))),
  );
}

/** A heading and what goes under it; data-help names the GET /api/help field. */
function helpSection(id, key, title, content) {
  return h("section", { class: "help-section", dataset: { help: key } }, h("h3", { class: "help-title", id, text: title }), content);
}

/** A table of [keys, what they do] rows, named by its heading: key caps, or for typing, the text with its code. */
function helpTable(id, key, title, rows) {
  const typing = key === "typing";
  const body = h("tbody", {}, (rows || []).map(([keys, what]) => h(
    "tr",
    {},
    h("td", {}, typing ? withCode(keys) : String(keys).split(", ").map((k) => kbd(k))),
    h("td", {}, withCode(what)),
  )));
  return helpSection(id, key, title, h("table", { class: "shortcuts", "aria-labelledby": id }, body));
}

/** Text with the parts between backticks in a code font (help_text rows); an unpaired backtick stays as typed. */
function withCode(text) {
  const parts = String(text ?? "").split("`");
  if (parts.length % 2 === 0) return String(text ?? "");
  return parts.map((part, i) => (i % 2 ? h("code", { text: part }) : part)).filter((part) => part !== "");
}

/**
 * Save every editor (the note on screen and closed ones still saving), then POST /api/quit and show the
 * stopped screen. When some text could not be saved, ask first: Quit anyway loses it (SPEC 4 and 6).
 */
export async function quitApp() {
  if (!(await saveEverything()) && !(await confirmQuitUnsaved())) return;
  try {
    await post("/api/quit", {});
  } catch {
    return; // api.js showed the error; the app keeps running
  }
  showStoppedScreen();
}

/** True when nothing typed is left unsaved. */
async function saveEverything() {
  const editor = state.currentEditor;
  let mod = null;
  try {
    mod = await import("./editor.js");
  } catch (err) {
    console.warn("The editor module did not load; saving the shown note only", err);
  }
  try {
    if (mod && typeof mod.flushAll === "function") return await mod.flushAll(editor);
    if (editor && typeof editor.flush === "function") return (await editor.flush()) !== false;
  } catch (err) {
    console.warn("Saving before quit failed", err);
    return false;
  }
  return true;
}

function confirmQuitUnsaved() {
  return new Promise((resolve) => {
    let settled = false;
    const done = (value) => {
      if (!settled) {
        settled = true;
        resolve(value);
      }
    };
    const text = h("p", { text: "Some notes are not saved yet. If you quit now, Edge on this PC keeps them and saves them the next time SAM Daybook starts. If you keep it running, it keeps trying." });
    modal({
      title: "Some notes are not saved yet",
      body: text,
      actions: [
        { label: "Keep running", ghost: true, onClick: () => done(false) },
        {
          label: "Try saving again",
          onClick: async () => {
            if (await saveEverything()) {
              done(true);
              return true;
            }
            text.textContent = "Still not saved. If you quit now, Edge on this PC keeps them for the next start. Keep running to keep trying.";
            return false;
          },
        },
        { label: "Quit anyway", danger: true, onClick: () => done(true) },
      ],
      onClose: () => done(false),
    });
  });
}

// A server for another copy of the app refused this window (api.js): its own server is gone, so it stops as after
// Quit, with that server's sentence. Its crash journal stays in Edge for its own copy.
onOtherCopy((message) => showStoppedScreen(message || "This window belongs to another copy of SAM Daybook."));

// The server stopped or started answering (api.js connection): the editors, the crash journal, the Radar and the nav
// hear it as "connection-lost" and "connection-restored".
onConnection((up) => emit(up ? "connection-restored" : "connection-lost"));

/** Stop this window: no more requests or timers, and one line in place of the app. message: why, when not Quit. */
export function showStoppedScreen(message) {
  state.stopped = true;
  stopRequests();
  emit("app-stopped");
  try {
    stopRouter();
  } catch (err) {
    console.warn(err);
  }
  const screen = h(
    "div",
    { class: "shell-screen", role: message ? "alert" : "status" },
    h("span", { class: "brand-mark" }, icon("notebook", { size: 18 })),
    h("p", { text: message || "SAM Daybook has stopped. You can close this window." }),
  );
  const app = document.getElementById("app");
  const overlays = document.getElementById("overlays");
  const skip = document.querySelector(".skip-link");
  if (skip) skip.hidden = true;                      // no page to skip to
  if (overlays) overlays.replaceChildren();
  if (app) app.replaceWith(screen);
  else document.body.prepend(screen);
  document.title = stoppedTitle(state.profile);
}

/**
 * The stopped window's title keeps its profile, like the running window's (served with the page): "SAM Daybook
 * (stopped)" for the real profile, "SAM Daybook (acceptance, stopped)" for the others. Scripts that look for
 * the window "SAM Daybook (acceptance)" or the real "SAM Daybook" then never take the wrong one.
 */
export function stoppedTitle(profile) {
  const name = String(profile || "").trim();
  return !name || name === "real" ? "SAM Daybook (stopped)" : `SAM Daybook (${name}, stopped)`;
}
