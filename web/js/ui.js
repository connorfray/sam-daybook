// ui.js: shared UI pieces (chips, dots, popovers, menus, toasts, banners, modals, date picker).
//
// Overlays (popover, menu, modal, date picker, and anything registered with
// registerOverlay) live in #overlays and form one stack. One global Escape handler
// closes the topmost overlay; focus returns to the element that opened it.
// A component that handles Escape itself should call event.preventDefault().

import { h, fmt, localTodayIso, daysBetween, addDays, parseIso, toIso, plural, clamp } from "./util.js";
import { svgIcon } from "./icons.js";

/** SVG icon element. opts {size = 16, label, cls}. */
export function icon(name, opts) {
  return svgIcon(name, opts);
}

/** <button class="icon-btn"> with an aria-label (and matching tooltip). */
export function iconButton(name, label, onClick, opts = {}) {
  return h("button", {
    type: "button",
    class: ["icon-btn", opts.small && "small", opts.cls],
    "aria-label": label,
    title: opts.title === undefined ? label : opts.title || null,
    onClick,
  }, icon(name, { size: opts.size || (opts.small ? 14 : 16) }));
}

/** Keyboard hint, e.g. kbd("Ctrl+K"). */
export function kbd(text) {
  return h("span", { class: "kbd", text });
}

// ---------------------------------------------------------------------------
// Chips and status dots
// ---------------------------------------------------------------------------

/**
 * Small inline label. kind adds "chip-<kind>" (cat, due, wait, id, muted, private).
 * onClick makes it a <button> (the click does not reach a clickable parent row); href makes it a link.
 */
export function chip(text, opts = {}) {
  const { kind, cls, title, onClick, href, icon: iconName } = opts;
  const classes = ["chip", kind && `chip-${kind}`, cls];
  let el;
  if (href) {
    el = h("a", { class: classes, href, title });
  } else if (onClick) {
    el = h("button", {
      type: "button",
      class: classes,
      title,
      onClick: (e) => {
        e.stopPropagation();
        onClick(e);
      },
    });
  } else {
    el = h("span", { class: classes, title });
  }
  if (iconName) el.append(icon(iconName, { size: 12 }));
  el.append(h("span", { class: "chip-text", text: String(text ?? "") }));
  return el;
}

function colorIndex(c) {
  const n = Number(c);
  return Number.isInteger(n) && n >= 0 && n <= 9 ? n : 0;
}

/** A tag that names no vendor or topic yet: the tooltip of its chip; canCreate when a click creates one. */
export function unknownTagTitle(name, canCreate = true) {
  return canCreate ? `No vendor or topic named ${name} yet. Click to create it.` : `No vendor or topic named ${name} yet.`;
}

/** A due: token that is not a date: the tooltip of its chip. */
export const BAD_DUE_TITLE = "Due date not recognized. Try due:fri, due:11/16, or due:tomorrow.";

/**
 * Category chip in its palette color. A string or null renders a muted chip with a dashed edge for a name with no
 * vendor or topic yet; with onClick it is a button whose menu offers to create one (tokens.js).
 */
export function catChip(category, opts = {}) {
  if (category == null || typeof category !== "object") {
    const name = category == null ? opts.name || "Unknown" : String(category);
    return chip(name, {
      kind: "muted",
      cls: "chip-unresolved",
      title: opts.title || unknownTagTitle(name, Boolean(opts.onClick)),
      onClick: opts.onClick,
      href: opts.href,
    });
  }
  const el = chip(category.name, {
    kind: "cat",
    cls: `cat-${colorIndex(category.color)}`,
    title: opts.title || category.name,
    onClick: opts.onClick,
    href: opts.href,
  });
  el.dataset.categoryId = String(category.id);
  return el;
}

/**
 * Due chip "Mon, Nov 16". Open tasks: red when overdue, amber within 2 days. Overdue is not color alone (WCAG 1.4.1):
 * an alert icon comes before the date, and screen readers read it as "Overdue".
 * opts {status, asOf (reference day, default today), onClick, title}
 */
export function dueChip(iso, opts = {}) {
  const ref = opts.asOf || localTodayIso();
  const open = !opts.status || opts.status === "open";
  const diff = iso ? daysBetween(ref, iso) : NaN;
  let cls = null;
  let note = "";
  if (open && Number.isFinite(diff)) {
    if (diff < 0) {
      cls = "overdue";
      note = `, ${plural(-diff, "day")} overdue`;
    } else if (diff <= 2) {
      cls = "soon";
    }
  }
  const text = fmt.dateShort(iso) || String(iso ?? "");
  const title = opts.title || (parseIso(iso) ? `Due ${fmt.date(iso)}${note}` : BAD_DUE_TITLE);
  const el = chip(text, { kind: "due", cls, title, onClick: opts.onClick });
  if (cls === "overdue") el.prepend(icon("circle-alert", { size: 12, label: "Overdue" }));
  return el;
}

/** "Waiting on Pat Lee" chip. */
export function waitChip(name, opts = {}) {
  const text = `Waiting on ${name}`;
  return chip(text, { kind: "wait", title: opts.title || text, onClick: opts.onClick, href: opts.href });
}

const DOT_CLASS = {
  ok: "ok",
  pending: "pending",
  planned: "pending",
  paused: "paused",
  paused_edited: "paused",
  paused_exists: "paused",
  paused_conflict: "paused",
  error: "error",
  folder_missing: "error",
  off: "off",
  none: "off",
};

const SYNC_LABELS = {
  ok: "Synced",
  pending: "Sync pending",
  planned: "Planned (dry run)",
  paused: "Paused",
  paused_edited: "Paused: edited outside the app",
  paused_exists: "Paused: file already exists",
  paused_conflict: "Paused: conflict copy found",
  error: "Sync error",
  folder_missing: "Folder missing",
  off: "Sync off",
  none: "Nothing to sync yet",
};

/** Short label for a SyncVendor status. */
export function syncLabel(status) {
  const s = String(status ?? "none");
  if (SYNC_LABELS[s]) return SYNC_LABELS[s];
  const text = s.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Status dot for a SyncVendor status: ok; pending/planned; paused_*; error/folder_missing; off/none. */
export function dot(syncStatus, opts = {}) {
  const status = String(syncStatus ?? "none");
  const cls = DOT_CLASS[status] || (status.startsWith("paused") ? "paused" : "off");
  const label = opts.label || syncLabel(status);
  return h("span", { class: ["dot", cls], role: "img", "aria-label": label, title: label });
}

// ---------------------------------------------------------------------------
// Overlay stack and the global Escape handler
// ---------------------------------------------------------------------------

const stack = [];

function overlaysRoot() {
  let root = document.getElementById("overlays");
  if (!root) {
    root = h("div", { id: "overlays" });
    document.body.append(root);
  }
  return root;
}

function addOverlay(entry) {
  stack.push(entry);
}

function dropOverlay(entry) {
  const i = stack.indexOf(entry);
  if (i >= 0) stack.splice(i, 1);
}

/** Number of open overlays (popovers, menus, modals, palette). */
export function overlayCount() {
  return stack.length;
}

/** Topmost overlay {kind, el, close} or null. kind: popover | menu | modal | palette | other. */
export function topOverlay() {
  return stack[stack.length - 1] || null;
}

/** Close the topmost overlay; true when one was open. */
export function closeTopOverlay(reason = "escape") {
  const top = topOverlay();
  if (!top) return false;
  top.close({ reason });
  dropOverlay(top);
  return true;
}

export function closeAllOverlays() {
  while (stack.length) closeTopOverlay("all");
}

/**
 * Close every popover and menu, the topmost first; dialogs and the palette stay. The router calls it before a view
 * swap: a popover belongs to the page under it (its anchor, or what it picks for).
 */
export function closePopovers() {
  for (const entry of stack.slice().reverse()) {
    if (entry.kind !== "popover" && entry.kind !== "menu") continue;
    entry.close({ reason: "route" });
    dropOverlay(entry);
  }
}

/**
 * Put a custom overlay on the stack so Escape and closeAllOverlays reach it.
 * Returns {remove()}; call remove() when the overlay closes by itself.
 */
export function registerOverlay({ kind = "other", el = null, close }) {
  const entry = { kind, el, close: (o) => close && close(o) };
  addOverlay(entry);
  return { remove: () => dropOverlay(entry) };
}

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || e.isComposing) return;
  if (closeTopOverlay("escape")) {
    e.preventDefault();
    e.stopPropagation();
  }
});

function runSafely(fn, ...args) {
  if (typeof fn !== "function") return undefined;
  try {
    const result = fn(...args);
    if (result && typeof result.then === "function") result.catch(reportError);
    return result;
  } catch (err) {
    reportError(err);
    return undefined;
  }
}

function reportError(err) {
  if (err && err.name === "ApiError") return; // api.js already showed a toast
  console.error(err);
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusables(root) {
  return Array.from(root.querySelectorAll(FOCUSABLE)).filter((el) => el.getClientRects().length > 0);
}

function appendContent(el, content) {
  if (content == null) return;
  if (Array.isArray(content)) content.forEach((c) => appendContent(el, c));
  else if (content instanceof Node) el.append(content);
  else el.append(h("div", { class: "popover-text", text: String(content) }));
}

// ---------------------------------------------------------------------------
// Popover
// ---------------------------------------------------------------------------

function anchorRect(anchor) {
  if (!anchor) return null;
  if (typeof anchor.getBoundingClientRect === "function") return anchor.getBoundingClientRect();
  if (typeof anchor.x === "number" && typeof anchor.y === "number") {
    return { left: anchor.x, right: anchor.x, top: anchor.y, bottom: anchor.y, width: 0, height: 0 };
  }
  return null;
}

function positionAt(el, r, placement, offset) {
  const m = 8;
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  el.style.maxHeight = `${vh - 2 * m}px`;
  el.style.left = "0px";
  el.style.top = "0px";
  const pw = el.offsetWidth;
  const ph = el.offsetHeight;
  const [side, align = "start"] = String(placement || "bottom-start").split("-");
  let top;
  let left;
  if (side === "left" || side === "right") {
    const toRight = r.right + offset;
    const toLeft = r.left - offset - pw;
    const fitsRight = toRight + pw <= vw - m;
    const fitsLeft = toLeft >= m;
    if (side === "right") left = fitsRight || !fitsLeft ? toRight : toLeft;
    else left = fitsLeft || !fitsRight ? toLeft : toRight;
    top = align === "end" ? r.bottom - ph : align === "center" ? r.top + (r.height - ph) / 2 : r.top;
  } else {
    const below = r.bottom + offset;
    const above = r.top - offset - ph;
    const fitsBelow = below + ph <= vh - m;
    const fitsAbove = above >= m;
    if (side === "top") top = fitsAbove || (!fitsBelow && r.top - m > vh - r.bottom - m) ? above : below;
    else top = fitsBelow || (!fitsAbove && vh - r.bottom - m >= r.top - m) ? below : above;
    left = align === "end" ? r.right - pw : align === "center" ? r.left + (r.width - pw) / 2 : r.left;
  }
  left = clamp(left, m, Math.max(m, vw - pw - m));
  top = clamp(top, m, Math.max(m, vh - ph - m));
  el.style.left = `${Math.round(left)}px`;
  el.style.top = `${Math.round(top)}px`;
}

/**
 * Show content in a popover under (or beside) anchor and keep it on screen.
 *   anchor   an Element, or {getBoundingClientRect(), focus?()} for a virtual anchor (caret position)
 *   content  Node, array of nodes, or text
 *   opts     {placement: "bottom-start" | "bottom-end" | "top-start" | "right-start" | ..., onClose({reason}),
 *             focus: true (move focus into the popover), className, role, label}
 * Returns {el, close(), reposition(), closed}. Calling popover() again on an anchor whose
 * popover is open closes it instead (toggle) and returns an already closed handle.
 * Closes on Escape, on a pointer press outside the popover and anchor, when focus moves to anything outside the
 * popover, its anchor and the overlays opened from it (so it never hides the focused control, WCAG 2.4.11), and on
 * close(). A virtual anchor's place for focus is the element that had focus when the popover opened (a text box).
 */
export function popover(anchor, content, opts = {}) {
  const {
    placement = "bottom-start",
    onClose,
    focus = true,
    className,
    role = "dialog",
    label,
    offset = 4,
    kind = "popover",
  } = opts;
  const anchorEl = anchor instanceof Element ? anchor : null;
  if (anchorEl && anchorEl.__dbPopover && !anchorEl.__dbPopover.closed) {
    anchorEl.__dbPopover.close({ reason: "toggle" });
    return { el: null, closed: true, close() {}, reposition() {} };
  }
  const opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : null;
  const home = anchorEl || opener;

  const el = h("div", { class: ["popover", className], role, "aria-label": label || null });
  appendContent(el, content);
  overlaysRoot().append(el);

  const handle = { el, closed: false, close, reposition };
  const entry = { kind, el, close: (o) => close(o) };
  addOverlay(entry);
  const tracksExpanded = anchorEl && (anchorEl.tagName === "BUTTON" || anchorEl.hasAttribute("aria-haspopup"));
  if (anchorEl) {
    anchorEl.__dbPopover = handle;
    if (tracksExpanded) anchorEl.setAttribute("aria-expanded", "true");
  }

  function reposition() {
    if (handle.closed) return;
    if (anchorEl && !anchorEl.isConnected) {
      close({ reason: "detached" });
      return;
    }
    const rect = anchorRect(anchor);
    if (rect) positionAt(el, rect, placement, offset);
  }

  /** Inside the popover, the given anchor, or an overlay opened from this one (a menu, a date picker, a dialog). */
  function owns(target, own) {
    if (el.contains(target) || (own && own.contains(target))) return true;
    const idx = stack.indexOf(entry);
    for (let i = idx + 1; i < stack.length; i += 1) {
      if (stack[i].el && stack[i].el.contains(target)) return true;
    }
    return false;
  }

  function onPointerDown(e) {
    if (!owns(e.target, anchorEl)) close({ reason: "outside" });
  }

  function onFocusIn(e) {
    if (e.target instanceof Node && !owns(e.target, home)) close({ reason: "focus" });
  }

  function onViewportChange(e) {
    if (e && e.type === "scroll" && e.target instanceof Node && el.contains(e.target)) return; // own list scrolling
    reposition();
  }

  function close({ reason = "close" } = {}) {
    if (handle.closed) return;
    handle.closed = true;
    dropOverlay(entry);
    document.removeEventListener("pointerdown", onPointerDown, true);
    document.removeEventListener("focusin", onFocusIn, true);
    window.removeEventListener("resize", onViewportChange);
    window.removeEventListener("scroll", onViewportChange, true);
    const active = document.activeElement;
    const focusWasInside = !active || active === document.body || el.contains(active);
    el.remove();
    if (anchorEl) {
      if (anchorEl.__dbPopover === handle) anchorEl.__dbPopover = null;
      if (tracksExpanded) anchorEl.setAttribute("aria-expanded", "false");
    }
    const anchorUsable = anchorEl ? anchorEl.isConnected : anchor && typeof anchor.focus === "function";
    if (reason !== "outside" && focusWasInside && anchorUsable && typeof anchor.focus === "function") {
      anchor.focus({ preventScroll: true });
    }
    runSafely(onClose, { reason });
  }

  reposition();
  document.addEventListener("pointerdown", onPointerDown, true);
  document.addEventListener("focusin", onFocusIn, true);
  window.addEventListener("resize", onViewportChange);
  window.addEventListener("scroll", onViewportChange, true);

  if (focus) {
    const target = el.querySelector("[autofocus]") || focusables(el)[0];
    if (target) target.focus({ preventScroll: true });
    else {
      el.tabIndex = -1;
      el.focus({ preventScroll: true });
    }
  }
  return handle;
}

// ---------------------------------------------------------------------------
// Menu
// ---------------------------------------------------------------------------

/**
 * Popup menu. items: [{label, icon, onSelect, danger, disabled, hint}] plus {separator: true}
 * and {heading: "Text"}. Arrow keys, Home, End move; Enter or Space selects; Escape or Tab closes.
 * opts {placement, label, className, onClose}
 */
export function menu(anchor, items, opts = {}) {
  const buttons = [];
  const content = [];
  let handle = null;
  for (const item of items || []) {
    if (!item) continue;
    if (item.separator) {
      content.push(h("div", { class: "menu-sep", role: "separator" }));
      continue;
    }
    if (item.heading) {
      content.push(h("div", { class: "menu-heading", role: "presentation", text: item.heading }));
      continue;
    }
    const btn = h(
      "button",
      {
        type: "button",
        role: "menuitem",
        tabindex: "-1",
        class: ["menu-item", item.danger && "danger"],
        disabled: Boolean(item.disabled),
        onClick: () => {
          if (item.disabled) return;
          handle.close({ reason: "select" });
          runSafely(item.onSelect);
        },
      },
      item.icon ? icon(item.icon) : null,
      h("span", { class: "menu-label", text: item.label }),
      item.hint ? h("span", { class: "menu-hint", text: item.hint }) : null,
    );
    buttons.push(btn);
    content.push(btn);
  }
  handle = popover(anchor, content, {
    placement: opts.placement || "bottom-start",
    className: ["menu", opts.className].filter(Boolean).join(" "),
    role: "menu",
    label: opts.label,
    focus: false,
    kind: "menu",
    onClose: opts.onClose,
  });
  if (handle.closed) return handle;

  const enabled = () => buttons.filter((b) => !b.disabled);
  handle.el.addEventListener("keydown", (e) => {
    const list = enabled();
    if (!list.length) return;
    const i = list.indexOf(document.activeElement);
    let next = null;
    if (e.key === "ArrowDown") next = list[(i + 1) % list.length];
    else if (e.key === "ArrowUp") next = list[(i - 1 + list.length) % list.length];
    else if (e.key === "Home") next = list[0];
    else if (e.key === "End") next = list[list.length - 1];
    else if (e.key === "Tab") {
      e.preventDefault();
      handle.close({ reason: "tab" });
      return;
    }
    if (next) {
      e.preventDefault();
      next.focus();
    }
  });
  const first = enabled()[0];
  if (first) first.focus({ preventScroll: true });
  else {
    handle.el.tabIndex = -1;
    handle.el.focus({ preventScroll: true });
  }
  return handle;
}

// ---------------------------------------------------------------------------
// Toasts and banners
// ---------------------------------------------------------------------------

const TOAST_ICONS = { success: "circle-check", error: "circle-alert", warn: "triangle-alert" };
const UNDO_KEYBOARD_MS = 20000;   // an Undo toast started from the keyboard: time to reach Undo, or to press Ctrl+Z
let toastRootEl = null;
const undoToasts = [];            // open toasts that offer Undo, oldest first: {el, run}

// How the user last acted, seen in the capture phase before any handler: a toast that follows a key (Enter on a
// button too) was started from the keyboard.
let lastInput = "pointer";
document.addEventListener("keydown", () => { lastInput = "keyboard"; }, true);
document.addEventListener("pointerdown", () => { lastInput = "pointer"; }, true);

let saying = null;                // texts for the live region in this frame

/**
 * Say text to screen readers through the polite live region #announcer (index.html). A region that appears with its
 * text is often not read, so this one is in the page from the start (WCAG 4.1.3). It is cleared, then set a frame
 * later, so the same words twice are read twice; texts sent in the same frame are read together.
 */
export function announce(text) {
  const region = document.getElementById("announcer");
  const words = String(text ?? "").replace(/\s+/g, " ").trim();
  if (!region || !words) return;
  if (!saying) {
    saying = [];
    region.textContent = "";
    requestAnimationFrame(() => {
      region.textContent = saying.join(" ");
      saying = null;
    });
  }
  saying.push(words);
}

function toastRoot() {
  if (!toastRootEl || !toastRootEl.isConnected) {
    toastRootEl = h("div", { class: "toasts", role: "region", "aria-label": "Notifications" });
    overlaysRoot().append(toastRootEl);
  }
  return toastRootEl;
}

/**
 * What the live region says for a toast that is not an error: its text, then its buttons and where they are (the
 * Notifications region, far from the keyboard), and for Undo that Ctrl+Z does it too.
 * "Task marked done. Undo button in Notifications, or press Ctrl+Z."
 */
function toastWords(text, labels, undo) {
  const said = String(text ?? "").trim();
  if (!labels.length) return said;
  const last = labels[labels.length - 1];
  const names = labels.length === 1 ? last : `${labels.slice(0, -1).join(", ")} and ${last}`;
  const buttons = `${names} button${labels.length === 1 ? "" : "s"} in Notifications`;
  return `${said}${/[.?]$/.test(said) ? "" : "."} ${buttons}${undo ? ", or press Ctrl+Z" : ""}.`;
}

/**
 * Brief message at the bottom of the window.
 * opts {kind: "info" | "success" | "warn" | "error", actions: [{label, onClick}], timeout (ms, 0 keeps it)}
 * An error is an alert of its own; any other text is read through the live region (announce), with its buttons
 * (toastWords). A toast with an action labeled Undo stays 8 s, or 20 s when the keyboard started it, and Ctrl+Z
 * outside a text field runs the newest one's Undo (runLatestUndo, main.js). Returns {el, close()}.
 */
export function toast(text, opts = {}) {
  const kind = opts.kind || "info";
  const actions = opts.actions || [];
  const undo = actions.find((a) => a.label === "Undo") || null;
  const longer = undo && lastInput === "keyboard";
  const timeout = opts.timeout ?? (longer ? UNDO_KEYBOARD_MS : actions.length ? 8000 : kind === "error" ? 7000 : 4000);
  const root = toastRoot();
  const el = h("div", { class: ["toast", kind], role: kind === "error" ? "alert" : null });
  if (TOAST_ICONS[kind]) el.append(icon(TOAST_ICONS[kind], { cls: "toast-icon" }));
  el.append(h("div", { class: "toast-text", text: String(text ?? "") }));
  for (const action of actions) {
    el.append(h("button", { type: "button", class: "toast-action", text: action.label, onClick: () => run(action) }));
  }
  el.append(iconButton("x", "Dismiss", () => close(), { small: true, cls: "toast-close", title: "" }));
  root.append(el);
  while (root.children.length > 4) root.firstElementChild.remove();
  const entry = undo ? { el, run: () => run(undo) } : null;
  if (entry) undoToasts.push(entry);
  if (kind !== "error") announce(toastWords(text, actions.map((a) => a.label), Boolean(undo)));

  let timer = null;
  const start = () => {
    clearTimeout(timer);
    if (timeout > 0) timer = setTimeout(close, timeout);
  };
  const stop = () => {
    clearTimeout(timer);
    timer = null;
  };
  el.addEventListener("mouseenter", stop);
  el.addEventListener("mouseleave", start);
  el.addEventListener("focusin", stop);
  el.addEventListener("focusout", start);
  start();

  function run(action) {
    close();
    runSafely(action.onClick);
  }

  function close() {
    stop();
    el.remove();
    const i = undoToasts.indexOf(entry);
    if (i >= 0) undoToasts.splice(i, 1);
  }
  return { el, close };
}

/** Ctrl+Z outside a text field (main.js): run the Undo of the newest toast on screen that offers one; true if one ran. */
export function runLatestUndo() {
  while (undoToasts.length) {
    const entry = undoToasts[undoToasts.length - 1];
    if (entry.el.isConnected) {
      entry.run();
      return true;
    }
    undoToasts.pop();                 // pushed out by newer toasts
  }
  return false;
}

const BANNER_ICONS = { info: "info", warn: "triangle-alert", error: "circle-alert", success: "circle-check" };

function bannerRoot() {
  let root = document.getElementById("banners");
  if (!root) {
    root = h("div", { id: "banners", class: "banners" });
    const main = document.getElementById("main");
    if (main) main.prepend(root);
    else document.body.prepend(root);
  }
  watchBanners(root);
  return root;
}

let watchedBanners = null;

/**
 * The banners stick to the top of the main column (app.css). Their height goes to --banners-h on the column, so focus
 * scrolling (scroll-padding-top) and the pages' own sticky bars stay below them instead of under them.
 */
function watchBanners(root) {
  if (watchedBanners === root || typeof ResizeObserver !== "function") return;
  watchedBanners = root;
  new ResizeObserver(() => {
    const column = root.parentElement;
    if (!column) return;
    const height = Math.ceil(root.getBoundingClientRect().height);   // 0 while there is none (display: none)
    if (height) column.style.setProperty("--banners-h", `${height}px`);
    else column.style.removeProperty("--banners-h");
  }).observe(root);
}

function findBanner(id) {
  const root = document.getElementById("banners");
  if (!root) return null;
  for (const el of root.children) if (el.dataset.bannerId === String(id)) return el;
  return null;
}

/**
 * App-level banner at the top of the main column; one per id (a second call replaces it).
 * opts {text (string or Node), kind: "info" | "warn" | "error", actions: [{label, onClick, primary, danger}],
 *       dismissible: true}
 * Returns {el, close()}.
 */
export function banner(id, opts = {}) {
  const { text, kind = "info", actions = [], dismissible = true } = opts;
  const el = h("div", {
    class: ["banner", kind],
    role: kind === "error" || kind === "warn" ? "alert" : "status",
    dataset: { bannerId: id },
  });
  el.append(icon(opts.icon || BANNER_ICONS[kind] || "info", { cls: "banner-icon" }));
  const body = h("div", { class: "banner-text" });
  if (text instanceof Node) body.append(text);
  else body.textContent = String(text ?? "");
  el.append(body);
  if (actions.length) {
    const bar = h("div", { class: "banner-actions" });
    for (const a of actions) {
      bar.append(h("button", {
        type: "button",
        class: ["btn", "small", a.primary && "primary", a.danger && "danger"],
        text: a.label,
        onClick: () => runSafely(a.onClick),
      }));
    }
    el.append(bar);
  }
  if (dismissible) el.append(iconButton("x", "Dismiss", () => clearBanner(id), { small: true, cls: "banner-close", title: "" }));
  const old = findBanner(id);
  if (old) old.replaceWith(el);
  else bannerRoot().append(el);
  return { el, close: () => clearBanner(id) };
}

export function clearBanner(id) {
  const el = findBanner(id);
  if (el) el.remove();
}

// ---------------------------------------------------------------------------
// Modal and confirm
// ---------------------------------------------------------------------------

let modalSeq = 0;

/**
 * Centered dialog with a backdrop; Tab stays inside; Escape or a backdrop click closes it.
 * opts {title, body (Node or text), actions: [{label, onClick({close}), primary, danger, ghost, close: true}],
 *       onClose({reason}), className, dismissOnBackdrop: true, label}
 * An action whose onClick returns (or resolves to) false keeps the modal open.
 * Returns {el, body, close()}.
 */
export function modal(opts = {}) {
  const { title, body, actions = [], onClose, className, dismissOnBackdrop = true, label } = opts;
  const prevFocus = document.activeElement;
  const dlg = h("div", { class: ["modal", className], role: "dialog", "aria-modal": "true", tabindex: "-1" });
  if (title) {
    const titleId = `modal-title-${(modalSeq += 1)}`;
    dlg.setAttribute("aria-labelledby", titleId);
    dlg.append(h("h2", { class: "modal-title", id: titleId, text: title }));
  } else if (label || typeof body === "string") {
    dlg.setAttribute("aria-label", label || body);
  }
  const bodyEl = h("div", { class: "modal-body" });
  if (body instanceof Node) bodyEl.append(body);
  else if (body != null) bodyEl.append(h("p", { text: String(body) }));
  dlg.append(bodyEl);

  let closed = false;
  const backdrop = h("div", { class: "modal-backdrop" }, dlg);
  const entry = { kind: "modal", el: backdrop, close: (o) => close(o) };

  function close({ reason = "close" } = {}) {
    if (closed) return;
    closed = true;
    dropOverlay(entry);
    backdrop.remove();
    if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
      prevFocus.focus({ preventScroll: true });
    }
    runSafely(onClose, { reason });
  }

  if (actions.length) {
    const bar = h("div", { class: "modal-actions" });
    for (const a of actions) {
      const btn = h("button", {
        type: "button",
        class: ["btn", a.primary && "primary", a.danger && "danger", a.ghost && "ghost"],
        text: a.label,
        disabled: Boolean(a.disabled),
        onClick: async () => {
          let result;
          try {
            btn.disabled = true;
            result = a.onClick ? await a.onClick({ close }) : undefined;
          } catch (err) {
            reportError(err);
            result = false;
          } finally {
            btn.disabled = Boolean(a.disabled);
          }
          if (result !== false && a.close !== false) close({ reason: "action" });
        },
      });
      bar.append(btn);
    }
    dlg.append(bar);
  }

  backdrop.addEventListener("pointerdown", (e) => {
    if (dismissOnBackdrop && e.target === backdrop) close({ reason: "backdrop" });
  });
  dlg.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const list = focusables(dlg);
    if (!list.length) {
      e.preventDefault();
      return;
    }
    const first = list[0];
    const last = list[list.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === dlg)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });

  overlaysRoot().append(backdrop);
  addOverlay(entry);
  const initial = dlg.querySelector("[autofocus]")
    || bodyEl.querySelector("input:not([type=hidden]), select, textarea")
    || dlg.querySelector(".modal-actions .btn.primary, .modal-actions .btn.danger")
    || focusables(dlg)[0];
  (initial || dlg).focus({ preventScroll: true });
  return { el: dlg, body: bodyEl, close };
}

/** Ask a yes or no question. Resolves true for OK, false for Cancel, Escape, or a backdrop click. */
export function confirm(text, opts = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (value) => {
      if (!settled) {
        settled = true;
        resolve(value);
      }
    };
    modal({
      title: opts.title,
      body: text,
      className: "modal-confirm",
      actions: [
        { label: opts.cancelLabel || "Cancel", ghost: true, onClick: () => done(false) },
        { label: opts.okLabel || "OK", primary: !opts.danger, danger: Boolean(opts.danger), onClick: () => done(true) },
      ],
      onClose: () => done(false),
    });
  });
}

/** One short line of guidance for an empty list or page. */
export function emptyState(text) {
  return h("p", { class: "empty", text });
}

/** A view whose data did not load says this while the server does not answer; its Try again button loads it again. */
export const NOT_RUNNING_TRY_AGAIN = "SAM Daybook is not running. Start it, then click Try again.";

/**
 * Why a view, or a part of one, did not load: the server is not running (a request with no answer,
 * status 0), or what it answered: "Coming up could not load: <server message>."
 */
export function loadProblem(what, err) {
  if (err && err.status === 0) return NOT_RUNNING_TRY_AGAIN;
  const reason = String((err && err.message) || "").trim().replace(/[.\s]+$/, "");
  return reason ? `${what} could not load: ${reason}.` : `${what} could not load.`;
}

/** loadProblem's sentence with a Try again button that runs retry. */
export function loadFailed(what, err, retry) {
  return h(
    "div",
    { class: "load-failed" },
    emptyState(loadProblem(what, err)),
    h("button", { type: "button", class: "btn small", text: "Try again", onClick: retry }),
  );
}

// ---------------------------------------------------------------------------
// Date picker
// ---------------------------------------------------------------------------

const DP_WEEKDAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

/**
 * Month calendar in a popover. opts {value (ISO), onPick(iso | null), allowClear, placement, onClose, label}
 * Arrows move by day and week, PageUp and PageDown by month, Home and End to the week edges,
 * Enter picks, Escape closes. Quick picks: Today, Tomorrow, Next Mon, In 1 week (and Clear).
 */
export function datePicker(anchor, opts = {}) {
  const { value = null, onPick, allowClear = false, placement = "bottom-start", label = "Choose a date" } = opts;
  const today = localTodayIso();
  const start = parseIso(value) ? toIso(parseIso(value)) : today;
  const selected = parseIso(value) ? start : null;
  let focusIso = start;
  let viewYear = parseIso(start).getFullYear();
  let viewMonth = parseIso(start).getMonth();

  const title = h("div", { class: "dp-title", "aria-live": "polite" });
  const grid = h("div", { class: "dp-grid", role: "grid", "aria-label": label });
  const root = h(
    "div",
    { class: "datepicker" },
    h(
      "div",
      { class: "dp-head" },
      iconButton("chevron-left", "Previous month", () => moveFocus(shiftMonth(focusIso, -1)), { small: true }),
      title,
      iconButton("chevron-right", "Next month", () => moveFocus(shiftMonth(focusIso, 1)), { small: true }),
    ),
    grid,
  );

  const quick = [
    ["Today", today],
    ["Tomorrow", addDays(today, 1)],
    ["Next Mon", nextWeekday(today, 0)],
    ["In 1 week", addDays(today, 7)],
  ];
  const quickRow = h("div", { class: "dp-quick" });
  for (const [text, iso] of quick) {
    quickRow.append(h("button", {
      type: "button",
      class: "btn small ghost",
      text,
      title: fmt.weekdayDate(iso),
      onClick: () => pick(iso),
    }));
  }
  if (allowClear) {
    quickRow.append(h("button", { type: "button", class: "btn small ghost dp-clear", text: "Clear", onClick: () => pick(null) }));
  }
  root.append(quickRow);

  const handle = popover(anchor, root, { placement, className: "dp-pop", label, focus: false, onClose: opts.onClose });
  if (handle.closed) return handle;

  grid.addEventListener("keydown", (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;   // the app's keys (Alt+Left and Alt+Right change the day)
    const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    let target = null;
    if (e.key in steps) target = addDays(focusIso, steps[e.key]);
    else if (e.key === "PageUp") target = shiftMonth(focusIso, -1);
    else if (e.key === "PageDown") target = shiftMonth(focusIso, 1);
    else if (e.key === "Home") target = addDays(focusIso, -parseIso(focusIso).getDay());
    else if (e.key === "End") target = addDays(focusIso, 6 - parseIso(focusIso).getDay());
    if (target) {
      e.preventDefault();
      moveFocus(target);
    }
  });

  function moveFocus(iso) {
    focusIso = iso;
    const d = parseIso(iso);
    viewYear = d.getFullYear();
    viewMonth = d.getMonth();
    render();
    const cell = grid.querySelector(`[data-iso="${iso}"]`);
    if (cell) cell.focus({ preventScroll: true });
  }

  function pick(iso) {
    handle.close({ reason: "select" });
    runSafely(onPick, iso);
  }

  function render() {
    title.textContent = `${MONTHS_LONG[viewMonth]} ${viewYear}`;
    grid.replaceChildren();
    const head = h("div", { class: "dp-row dp-weekdays", role: "row" });
    for (const wd of DP_WEEKDAYS) head.append(h("span", { class: "dp-wd", role: "columnheader", text: wd }));
    grid.append(head);
    const first = new Date(viewYear, viewMonth, 1);
    let iso = addDays(toIso(first), -first.getDay());
    for (let week = 0; week < 6; week += 1) {
      const row = h("div", { class: "dp-row", role: "row" });
      for (let i = 0; i < 7; i += 1) {
        const d = parseIso(iso);
        const cellIso = iso;
        row.append(h("button", {
          type: "button",
          role: "gridcell",
          class: [
            "dp-day",
            d.getMonth() !== viewMonth && "other",
            cellIso === today && "today",
            cellIso === selected && "selected",
          ],
          tabindex: cellIso === focusIso ? "0" : "-1",
          "aria-label": fmt.weekdayDate(cellIso),
          "aria-selected": cellIso === selected ? "true" : null,
          "aria-current": cellIso === today ? "date" : null,
          dataset: { iso: cellIso },
          text: String(d.getDate()),
          onClick: () => pick(cellIso),
        }));
        iso = addDays(iso, 1);
      }
      grid.append(row);
    }
    handle.reposition();
  }

  render();
  const cell = grid.querySelector(`[data-iso="${focusIso}"]`);
  if (cell) cell.focus({ preventScroll: true });
  return handle;
}

function shiftMonth(iso, n) {
  const d = parseIso(iso);
  const day = d.getDate();
  const target = new Date(d.getFullYear(), d.getMonth() + n, 1);
  const last = new Date(target.getFullYear(), target.getMonth() + 1, 0).getDate();
  target.setDate(Math.min(day, last));
  return toIso(target);
}

/** Next occurrence of a Python weekday (Mon = 0) strictly after iso. */
function nextWeekday(iso, pyWd) {
  const d = parseIso(iso);
  const cur = (d.getDay() + 6) % 7;
  const delta = ((pyWd - cur + 7) % 7) || 7;
  return addDays(iso, delta);
}
