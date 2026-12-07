// main.js: boots the app.
//
// Bootstrap, theme (setting system | light | dark, following prefers-color-scheme for system), look (setting look:
// data-look on <html> for a look of css/looks.css, no attribute for Classic),
// nav, the Radar panel (radar.js, loaded dynamically so a missing module cannot stop the app),
// routes, global keys, the midnight check, the pagehide flush, and the crash journal (journal.js).

import { h, addDays, localTodayIso, nowIso } from "./util.js";
import { icon, iconButton, overlayCount, topOverlay, toast, runLatestUndo } from "./ui.js";
import { state, on, emit, loadBootstrap, saveSetting, lookName } from "./state.js";
import {
  route, redirect, start, navigate, current, isMissingModuleError, missingFileText, setDefault, parseHash,
} from "./router.js";
import { mountNav } from "./nav.js";
import { togglePalette, openPalette, isPaletteOpen } from "./palette.js";
import { startJournal } from "./journal.js";

const THEME_CACHE = "daybook.theme";
const LOOK_CACHE = "daybook.look";
const NARROW = window.matchMedia("(max-width: 1099px)");
const DARK = window.matchMedia("(prefers-color-scheme: dark)");

// Apply the last known theme and look as early as a module can, so a dark window does not stay light and a look
// does not stay Classic until the bootstrap answers. look.js, a plain script in <head>, has already put a cached
// look on the page before the first paint; here its name is checked (a look this window does not know comes off).
// A look never comes without a theme (its colors are set per theme): with none cached, the system's.
try {
  const cached = localStorage.getItem(THEME_CACHE);
  if (cached === "dark" || cached === "light") setThemeAttr(cached);
  const look = lookName(localStorage.getItem(LOOK_CACHE));
  if (look !== "classic" && !document.documentElement.dataset.theme) setThemeAttr(DARK.matches ? "dark" : "light");
  setLookAttr(look);
} catch {
  // storage may be unavailable; the CSS media query covers the system theme
}

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------

function setThemeAttr(theme) {
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme;
}

/** Resolve setting theme (system | light | dark) and apply it. */
export function applyTheme() {
  const pref = state.settings.theme || "system";
  const theme = pref === "dark" || (pref !== "light" && DARK.matches) ? "dark" : "light";
  setThemeAttr(theme);
  try {
    localStorage.setItem(THEME_CACHE, theme);
  } catch {
    // ignore
  }
  return theme;
}

// ---------------------------------------------------------------------------
// Look
// ---------------------------------------------------------------------------

function setLookAttr(look) {
  if (look === "classic") delete document.documentElement.dataset.look;   // Classic is the page with no attribute
  else document.documentElement.dataset.look = look;
}

/** Apply setting look (state.LOOKS; anything else is Classic) and cache it for the next load. */
export function applyLook() {
  const look = lookName(state.settings.look);
  setLookAttr(look);
  try {
    if (look === "classic") localStorage.removeItem(LOOK_CACHE);
    else localStorage.setItem(LOOK_CACHE, look);
  } catch {
    // ignore
  }
  return look;
}

// ---------------------------------------------------------------------------
// Radar panel
// ---------------------------------------------------------------------------

const app = () => document.getElementById("app");
let rail = null;

function radarIsHidden() {
  const el = app();
  if (NARROW.matches) return !el.classList.contains("radar-open");
  return el.classList.contains("radar-collapsed");
}

function updateRail() {
  if (!rail) return;
  const hidden = radarIsHidden();
  const btn = rail.firstElementChild;
  btn.setAttribute("aria-label", hidden ? "Show radar (Ctrl+J)" : "Hide radar (Ctrl+J)");
  btn.title = hidden ? "Show radar (Ctrl+J)" : "Hide radar (Ctrl+J)";
  btn.setAttribute("aria-expanded", hidden ? "false" : "true");
  btn.replaceChildren(icon(hidden ? "panel-right-open" : "panel-right-close"));
}

/** Collapse or expand the radar on wide windows; save=true stores setting radar_collapsed. */
function setRadarCollapsed(collapsed, save) {
  app().classList.toggle("radar-collapsed", collapsed);
  if (save && Boolean(state.settings.radar_collapsed) !== collapsed) saveSetting("radar_collapsed", collapsed);
  updateRail();
  emit("radar-collapsed", { collapsed });
}

let radarReturn = null;   // where focus was when Ctrl+J slid the narrow radar open: {el, blockId, caret}

/** The focused element (and the note block being edited, if any), to go back to when the radar hides. */
function rememberFocus() {
  const a = document.activeElement;
  if (!a || a === document.body || document.getElementById("radar").contains(a)) return null;
  const block = a.classList.contains("ed-input") ? a.closest(".ed-block") : null;
  return { el: a, blockId: block ? block.dataset.id : null, caret: block ? a.selectionStart : null };
}

function returnFocus(saved) {
  if (saved && saved.el && saved.el.isConnected && saved.el.getClientRects().length) {
    saved.el.focus({ preventScroll: true });
    return;
  }
  // The note's text box leaves the page when it loses focus: edit the same block again, caret where it was.
  const editor = state.currentEditor;
  if (saved && saved.blockId && editor && typeof editor.hasBlock === "function" && editor.hasBlock(saved.blockId)) {
    editor.focusBlock(saved.blockId, { caret: saved.caret, scroll: false });
    return;
  }
  document.getElementById("main").focus({ preventScroll: true });
}

function focusRadar() {
  const radar = document.getElementById("radar");
  const target = radar.querySelector('.radar-text[tabindex="0"]') || radar.querySelector(".radar-add-input") || radar;
  target.focus({ preventScroll: true });
}

/**
 * Ctrl+J: on wide windows collapse or expand (saved); below 1100 px slide the radar over the note.
 * Keyboard focus never drops to the page: hiding the radar while focus is in it goes back to where focus
 * was before it opened (narrow) or to the rail's Show radar button (wide); showing it from the rail moves
 * focus into it. opts.pointer: closed by a click elsewhere, or by focus moving out of it, which places focus itself.
 */
function toggleRadar(force, opts = {}) {
  const active = document.activeElement;
  const inRadar = document.getElementById("radar").contains(active);
  const lost = !active || active === document.body;
  if (NARROW.matches) {
    const wasOpen = app().classList.contains("radar-open");
    const open = force === undefined ? !wasOpen : Boolean(force);
    if (open && !wasOpen) radarReturn = rememberFocus();
    app().classList.toggle("radar-open", open);
    updateRail();
    emit("radar-collapsed", { collapsed: !open });
    if (open) {
      document.getElementById("radar").focus?.({ preventScroll: true });
    } else if (wasOpen) {
      if ((inRadar || lost) && !opts.pointer) returnFocus(radarReturn);
      radarReturn = null;
    }
    return;
  }
  const collapsed = force === undefined ? !app().classList.contains("radar-collapsed") : !force;
  const fromRail = Boolean(rail && rail.contains(active));
  setRadarCollapsed(collapsed, true);
  if (collapsed && (inRadar || lost)) rail.firstElementChild.focus({ preventScroll: true });
  else if (!collapsed && (fromRail || lost)) focusRadar();
}

/**
 * The narrow radar lies over the note and over its own rail: when focus moves anywhere else (Shift+Tab into the note,
 * Tab past its last control to the rail's Show radar button, a click on a field), it slides away, so it never hides
 * the focused control (WCAG 2.4.11). Its menus, date pickers, dialogs and toasts are in #overlays and keep it open.
 */
function onFocusIn(e) {
  if (!NARROW.matches || !app().classList.contains("radar-open")) return;
  const target = e.target;
  if (!(target instanceof Node)) return;
  if (document.getElementById("radar").contains(target) || document.getElementById("overlays").contains(target)) return;
  toggleRadar(false, { pointer: true });
}

async function mountRadarPanel() {
  const el = document.getElementById("radar");
  el.tabIndex = -1;
  try {
    const mod = await import("./radar.js");
    if (typeof mod.mountRadar !== "function") throw new TypeError("radar.js has no mountRadar export");
    await mod.mountRadar(el);
  } catch (err) {
    if (isMissingModuleError(err)) {
      el.replaceChildren(h("div", { class: "radar-placeholder" }, h("p", { class: "empty", text: missingFileText(err) })));
    } else {
      console.error("The radar failed to load", err);
      el.replaceChildren(h("div", { class: "radar-placeholder" }, h("p", { class: "empty", text: "Radar could not load." })));
    }
  }
}

// ---------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------

function registerRoutes() {
  setDefault("#/today");
  redirect("/today", () => `#/day/${state.today || localTodayIso()}`, "today");
  route("/day/:date", () => import("./views/day.js"), "day");
  route("/task/:id", () => import("./views/task.js"), "task");
  route("/history", () => import("./views/history.js"), "history");
  redirect("/library", "#/library/vendors", "library");
  route("/library/:tab", () => import("./views/library.js"), "library");
  route("/category/:id", () => import("./views/record.js"), "category");
  route("/people", () => import("./views/people.js"), "people");
  route("/person/:id", () => import("./views/person.js"), "person");
  route("/recap", () => import("./views/recap.js"), "recap");
  route("/search", () => import("./views/search.js"), "search");
  route("/settings", () => import("./views/settings.js"), "settings");
}

// ---------------------------------------------------------------------------
// Keys
// ---------------------------------------------------------------------------

function modalOpen() {
  const top = topOverlay();
  return Boolean(top && (top.kind === "modal" || top.kind === "palette"));
}

function stepDay(n) {
  // The hash is the latest intent: a second Alt+Left pressed while the first is still loading counts.
  const m = /^\/day\/(\d{4}-\d{2}-\d{2})$/.exec(parseHash(location.hash).path);
  const routed = m && addDays(m[1], 0) ? m[1] : null;
  const base = routed || state.currentDay || state.today || localTodayIso();
  navigate(`#/day/${addDays(base, n)}`);
}

function focusSearch() {
  const { name } = current();
  if (name === "search") {
    const input = document.querySelector('#main input[type="search"], #main .search-input, #main input');
    if (input) {
      input.focus();
      input.select?.();
      return;
    }
  }
  navigate("#/search");
}

// Inputs that take typing: Ctrl+Z there is the field's own undo (a note line is a textarea, so its undo stays too)
const NOT_TYPED = new Set(["checkbox", "radio", "button", "submit", "reset", "image", "file", "color", "range", "hidden"]);

function takesTyping(el) {
  if (!el || !(el instanceof Element)) return false;
  if (el.isContentEditable || el.tagName === "TEXTAREA") return true;
  return el.tagName === "INPUT" && !NOT_TYPED.has(String(el.type).toLowerCase());
}

function onGlobalKey(e) {
  if (state.stopped || e.isComposing) return;
  const ctrl = e.ctrlKey || e.metaKey;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;

  if (ctrl && !e.altKey && !e.shiftKey && key === "k") {
    e.preventDefault();
    if (isPaletteOpen() || !modalOpen()) togglePalette();
    return;
  }
  if (modalOpen()) return;
  // Alt+Left, Alt+Right and Alt+Home change the day, unless the control with focus used the key itself
  const dayKey = e.altKey && !ctrl && !e.shiftKey && !e.defaultPrevented;
  if (ctrl && !e.altKey && !e.shiftKey && key === "j") {
    e.preventDefault();
    toggleRadar();
  } else if (ctrl && !e.altKey && !e.shiftKey && key === "f") {
    e.preventDefault();
    focusSearch();
  } else if (dayKey && key === "ArrowLeft") {
    e.preventDefault();
    stepDay(-1);
  } else if (dayKey && key === "ArrowRight") {
    e.preventDefault();
    stepDay(1);
  } else if (dayKey && key === "Home") {
    e.preventDefault();
    navigate("#/today");
  } else if (ctrl && !e.altKey && !e.shiftKey && key === "z" && !e.defaultPrevented && !takesTyping(e.target)) {
    // Outside a text field, Ctrl+Z runs the newest toast's Undo, which is hard to reach from the keyboard
    if (runLatestUndo()) e.preventDefault();
  } else if (key === "Escape" && !e.defaultPrevented && overlayCount() === 0) {
    if (NARROW.matches && app().classList.contains("radar-open")) {
      e.preventDefault();
      toggleRadar(false);
    }
  }
}

// ---------------------------------------------------------------------------
// Midnight check and unload
// ---------------------------------------------------------------------------

function midnightCheck() {
  if (state.stopped || !state.today) return;
  const today = localTodayIso();
  if (today === state.today) return;
  const editor = state.currentEditor;
  if (editor && typeof editor.isTyping === "function" && editor.isTyping()) return;
  const previous = state.today;
  state.today = today;
  state.now = nowIso();
  emit("today-changed", { today, previous });
  const { name, params } = current();
  if (name === "day" && params.date === previous) navigate(`#/day/${today}`);
}

function flushOnHide() {
  const editor = state.currentEditor;
  if (!editor) return;
  try {
    if (typeof editor.flushKeepalive === "function") editor.flushKeepalive();
  } catch (err) {
    console.warn("Flush on pagehide failed", err);
  }
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

function bootError(err) {
  const offline = err && err.status === 0;
  const message = offline
    ? "SAM Daybook is not running. Start it from its desktop icon or the Start menu, then click Try again."
    : "SAM Daybook could not load.";
  console.error("Bootstrap failed", err);
  const screen = h(
    "div",
    { class: "shell-screen", role: "alert" },
    h("span", { class: "brand-mark" }, icon("notebook", { size: 18 })),
    h("p", { text: message }),
    h("button", { type: "button", class: "btn", text: "Try again", onClick: () => location.reload() }),
  );
  app().replaceWith(screen);
  document.documentElement.dataset.booted = "error";
}

async function boot() {
  try {
    await loadBootstrap();
  } catch (err) {
    bootError(err);
    return;
  }
  applyTheme();
  applyLook();
  DARK.addEventListener("change", () => {
    if ((state.settings.theme || "system") === "system") applyTheme();
  });
  on("settings-changed", ({ key } = {}) => {
    if (!key || key === "theme") applyTheme();
    if (!key || key === "look") applyLook();
    if (key === "radar_collapsed" && !NARROW.matches) {
      app().classList.toggle("radar-collapsed", Boolean(state.settings.radar_collapsed));
      updateRail();
    }
  });

  mountNav(document.getElementById("nav"));

  rail = h("div", { class: "radar-rail" }, iconButton("panel-right-open", "Show radar (Ctrl+J)", () => toggleRadar()));
  app().append(rail);
  app().classList.toggle("radar-collapsed", Boolean(state.settings.radar_collapsed));
  updateRail();
  NARROW.addEventListener("change", () => {
    app().classList.remove("radar-open");
    updateRail();
  });
  on("radar-toggle", ({ force } = {}) => toggleRadar(force));
  on("palette-open", () => openPalette());
  document.getElementById("main").addEventListener("pointerdown", () => {
    if (NARROW.matches && app().classList.contains("radar-open")) toggleRadar(false, { pointer: true });
  });
  document.addEventListener("focusin", onFocusIn);

  document.addEventListener("keydown", onGlobalKey);
  setInterval(midnightCheck, 60000);
  window.addEventListener("focus", midnightCheck);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) midnightCheck();
  });
  window.addEventListener("pagehide", flushOnHide);

  // Notes left in the crash journal by a window that is gone are saved before the first note loads, so it
  // opens with them (never waits more than 2 s; later checks keep trying).
  await Promise.race([startJournal().catch(() => 0), new Promise((resolve) => setTimeout(resolve, 2000))]);

  registerRoutes();
  const radarReady = mountRadarPanel();
  try {
    await start();
  } catch (err) {
    console.error("Router failed to start", err);
    toast("This page could not load. Click Today, or press Ctrl+R.", { kind: "error" });
  }
  await radarReady;
  document.documentElement.dataset.booted = "1";
}

boot();
