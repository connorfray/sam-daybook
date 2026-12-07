// router.js: hash routes ("#/day/2026-11-03", "#/search?q=quillstream").
//
//   route("/day/:date", () => import("./views/day.js"), "day")
//   redirect("/today", () => "#/day/" + state.today)
//   start(); navigate("#/history"); current() -> {name, params, query}
//
// Views export `async function mount(el, params, query)` and may return
// {unmount?(), beforeLeave?() -> Promise}. Before switching, the router awaits the current
// view's beforeLeave (the editor flush); resolving to false cancels the navigation. Open popovers
// and menus close before the swap (dialogs and the palette stay). A new page is spoken: its h1
// takes the focus after a sidebar link, or its words go to the live region (speakPage).
// A view module that cannot be fetched (a missing file, or a missing dependency) renders a
// quiet placeholder that says so, so the rest of the app keeps working.

import { h } from "./util.js";
import { state } from "./state.js";
import { closePopovers, announce } from "./ui.js";

const routes = [];
const listeners = new Set();
let defaultHash = "#/today";
let currentView = null;    // {name, params, query, hash, handle, el}
let navToken = 0;
let started = false;

function compile(pattern) {
  const keys = [];
  const clean = normalizePath(pattern);
  const source = clean
    .split("/")
    .map((part) => {
      if (part.startsWith(":")) {
        keys.push(part.slice(1));
        return "([^/]+)";
      }
      return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    })
    .join("/");
  return { regex: new RegExp(`^${source}$`), keys };
}

function normalizePath(path) {
  let p = String(path || "").trim();
  if (p.startsWith("#")) p = p.slice(1);
  if (!p.startsWith("/")) p = `/${p}`;
  if (p.length > 1 && p.endsWith("/")) p = p.slice(0, -1);
  return p;
}

/** "#/search?q=a" -> {path: "/search", query: {q: "a"}} */
export function parseHash(hash) {
  const raw = String(hash || "").replace(/^#/, "");
  const qi = raw.indexOf("?");
  const path = normalizePath(qi >= 0 ? raw.slice(0, qi) : raw);
  const query = {};
  if (qi >= 0) {
    for (const [k, v] of new URLSearchParams(raw.slice(qi + 1))) query[k] = v;
  }
  return { path, query };
}

function toHash(target) {
  const s = String(target || "");
  if (s.startsWith("#")) return s;
  return `#${s.startsWith("/") ? s : `/${s}`}`;
}

/** Register a view. name defaults to the first path segment ("/library/:tab" -> "library"). */
export function route(pattern, loader, name) {
  const { regex, keys } = compile(pattern);
  const routeName = name || normalizePath(pattern).split("/")[1] || "root";
  routes.push({ pattern, regex, keys, loader, name: routeName, redirect: null });
}

/** Register a redirect. to is a hash string or fn(params, query) -> hash. Uses history.replaceState. */
export function redirect(pattern, to, name) {
  const { regex, keys } = compile(pattern);
  const routeName = name || normalizePath(pattern).split("/")[1] || "root";
  routes.push({ pattern, regex, keys, loader: null, name: routeName, redirect: to });
}

/** Hash used for "#/" and an empty hash (default "#/today"). */
export function setDefault(hash) {
  defaultHash = toHash(hash);
}

function match(path) {
  for (const r of routes) {
    const m = r.regex.exec(path);
    if (!m) continue;
    const params = {};
    r.keys.forEach((key, i) => {
      try {
        params[key] = decodeURIComponent(m[i + 1]);
      } catch {
        params[key] = m[i + 1];
      }
    });
    return { route: r, params };
  }
  return null;
}

/** True when a dynamic import failed because a module could not be fetched (404 or offline). */
export function isMissingModuleError(err) {
  const msg = String((err && err.message) || err || "");
  return (err instanceof TypeError || (err && err.name === "TypeError"))
    && /dynamically imported module|Failed to fetch|Importing a module script failed|error loading dynamically imported module/i.test(msg);
}

/**
 * A page or panel whose module is missing or is not one: the file the import error names, as a path
 * in the app folder ("web\js\views\day.js" for .../static/js/views/day.js), when it names one.
 */
export function missingFileText(err) {
  const m = /\/static\/([^\s?#'"]+\.js)/.exec(String((err && err.message) || ""));
  const file = m ? ` (web\\${m[1].replace(/\//g, "\\")})` : "";
  return `A file is missing from the SAM Daybook folder${file}. Run Set up SAM Daybook again.`;
}

function viewRoot() {
  const main = document.getElementById("main");
  if (!main.querySelector(":scope > #banners")) {
    main.prepend(h("div", { id: "banners", class: "banners" }));
  }
  return main;
}

function placeholder(text, withLink) {
  return h(
    "div",
    { class: "page view-placeholder" },
    h("p", { class: "empty", text }),
    withLink ? h("p", {}, h("a", { href: "#/today", text: "Go to Today" })) : null,
  );
}

function notify() {
  const info = current();
  for (const fn of Array.from(listeners)) {
    try {
      fn(info);
    } catch (err) {
      console.error("Route listener failed", err);
    }
  }
}

/**
 * The page's heading takes the focus (focusable from script only, so no Tab stop). A redraw that replaces it while it
 * has focus (a record page reloads its header) gives the focus to the new heading, not to the page body.
 */
function focusHeading(view, heading) {
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  heading.addEventListener("blur", () => {
    queueMicrotask(() => {
      if (heading.isConnected || currentView !== view) return;
      const active = document.activeElement;
      if (active && active !== document.body) return;
      const next = view.el.querySelector("h1");
      if (next) focusHeading(view, next);
    });
  }, { once: true });
}

/**
 * Say which page opened (WCAG 4.1.3 and 2.4.3). After a sidebar link (focus still in the nav), focus moves to the
 * page's h1, so the next Tab is the page's first control, and a screen reader reads the heading as focus lands; any
 * other way (Alt+Right, the palette, a link in a page) leaves focus where it is and puts the heading's words in the
 * live region. The first page after the window opens, and the same page shown again, say nothing.
 */
function speakPage(view, leftHash) {
  if (!leftHash || leftHash === view.hash) return;
  const heading = view.el.querySelector("h1");
  if (!heading) return;
  const nav = document.getElementById("nav");
  const active = document.activeElement;
  if (nav && active && nav.contains(active)) focusHeading(view, heading);
  else announce(heading.innerText || heading.textContent);
}

/** Called after every route change with {name, params, query}. Returns an unsubscribe function. */
export function onRouteChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

async function resolve(hash) {
  const token = ++navToken;
  const { path, query } = parseHash(hash);
  if (path === "/") {
    replaceHash(defaultHash);
    return;
  }
  const found = match(path);
  if (found && found.route.redirect) {
    const r = found.route.redirect;
    const target = typeof r === "function" ? r(found.params, query) : r;
    replaceHash(target);
    return;
  }

  // 1. Let the current view finish its work (editor flush).
  const leaving = currentView;
  if (leaving && leaving.handle && typeof leaving.handle.beforeLeave === "function") {
    let ok = true;
    try {
      ok = await leaving.handle.beforeLeave();
    } catch (err) {
      console.warn("beforeLeave failed; leaving anyway", err);
    }
    if (token !== navToken) return;
    if (ok === false) {
      history.replaceState(null, "", leaving.hash);
      return;
    }
  }

  // 2. Load the next view's module while the current one stays on screen.
  let mod = null;
  let failure = null;
  if (found) {
    try {
      mod = await found.route.loader();
    } catch (err) {
      failure = err;
    }
    if (token !== navToken) return;
  }

  // 3. Swap. A popover or menu belongs to the page under it (a date picker for its day, a row's menu), so it goes first.
  closePopovers();
  if (leaving && leaving.handle && typeof leaving.handle.unmount === "function") {
    try {
      leaving.handle.unmount();
    } catch (err) {
      console.error("unmount failed", err);
    }
  }
  if (leaving && leaving.el) leaving.el.remove();
  state.currentEditor = null;
  state.currentDay = null;

  const main = viewRoot();
  const el = h("div", { class: "view" });
  main.append(el);
  main.scrollTop = 0;
  const name = found ? found.route.name : "not-found";
  const params = found ? found.params : {};
  currentView = { name, params, query, hash: toHash(hash), handle: null, el };

  if (!found) {
    el.append(placeholder("Page not found.", true));
  } else if (failure) {
    if (isMissingModuleError(failure)) {
      el.append(placeholder(missingFileText(failure)));
    } else {
      console.error(`The ${name} page failed to load`, failure);
      el.append(placeholder("This page could not load."));
    }
  } else if (!mod || typeof mod.mount !== "function") {
    el.append(placeholder(missingFileText(null)));
  } else {
    try {
      const handle = await mod.mount(el, params, query);
      if (token !== navToken) {
        if (handle && typeof handle.unmount === "function") handle.unmount();
        return;
      }
      currentView.handle = handle || null;
    } catch (err) {
      if (token !== navToken) return;
      console.error(`The ${name} page failed to load`, err);
      el.replaceChildren(placeholder("This page could not load."));
    }
  }
  const active = document.activeElement;
  if (!active || active === document.body || !active.isConnected) main.focus({ preventScroll: true });
  speakPage(currentView, leaving ? leaving.hash : null);
  notify();
}

function replaceHash(target) {
  const hash = toHash(target);
  history.replaceState(null, "", hash);
  return resolve(hash);
}

function onHashChange() {
  resolve(location.hash);
}

/** Start listening; resolves when the first route has rendered. */
export function start() {
  if (!started) {
    started = true;
    window.addEventListener("hashchange", onHashChange);
  }
  return resolve(location.hash);
}

/** Stop routing and unmount the current view (used after Quit). */
export function stop() {
  window.removeEventListener("hashchange", onHashChange);
  started = false;
  navToken += 1;
  if (currentView && currentView.handle && typeof currentView.handle.unmount === "function") {
    try {
      currentView.handle.unmount();
    } catch (err) {
      console.error("unmount failed", err);
    }
  }
  currentView = null;
}

/**
 * Go to a hash ("#/day/2026-11-03", "/history", "settings").
 * opts {replace: replace the history entry, force: render again when the hash is unchanged}
 */
export function navigate(target, opts = {}) {
  const hash = toHash(target);
  if (hash === location.hash) {
    if (opts.force) return resolve(hash);
    return Promise.resolve();
  }
  if (opts.replace) return replaceHash(hash);
  location.hash = hash;
  return Promise.resolve();
}

/** The route on screen: {name, params, query} ("not-found" when nothing matched). */
export function current() {
  if (currentView) return { name: currentView.name, params: { ...currentView.params }, query: { ...currentView.query } };
  const { path, query } = parseHash(location.hash);
  const found = match(path);
  return { name: found ? found.route.name : "not-found", params: found ? found.params : {}, query };
}
