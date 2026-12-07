// palette.js: Ctrl+K command palette.
//
// Matches categories (names and aliases), people (name, role, org), dates typed in plain
// words ("oct 28", "yesterday", "11/16"; parsed by GET /api/dates/parse), and actions
// (Today, Search for "...", Settings, Recap, History, Library, People).
// Up and Down move, Enter jumps, Escape closes.

import { h, fmt } from "./util.js";
import { icon, kbd, registerOverlay } from "./ui.js";
import { state } from "./state.js";
import { get } from "./api.js";
import { navigate } from "./router.js";

const MAX_CATEGORIES = 7;
const MAX_PEOPLE = 5;
// Combining diacritical marks (U+0300 to U+036F), built from char codes so the source stays ASCII.
const COMBINING_MARKS = new RegExp(`[${String.fromCharCode(0x300)}-${String.fromCharCode(0x36f)}]`, "g");

let session = null;   // the open palette, or null

export function isPaletteOpen() {
  return session !== null;
}

export function togglePalette() {
  if (session) closePalette();
  else openPalette();
}

export function closePalette() {
  if (!session) return;
  const s = session;
  session = null;
  s.overlay.remove();
  s.root.remove();
  clearTimeout(s.dateTimer);
  if (s.returnFocus && s.returnFocus.isConnected && typeof s.returnFocus.focus === "function") {
    s.returnFocus.focus({ preventScroll: true });
  }
}

/** Open the palette, optionally with text already typed. */
export function openPalette(initial = "") {
  if (session) {
    session.input.focus();
    return;
  }
  const input = h("input", {
    class: "palette-input",
    type: "text",
    role: "combobox",
    "aria-expanded": "true",
    "aria-controls": "palette-list",
    "aria-autocomplete": "list",
    "aria-label": "Jump to a vendor, topic, person, or date",
    placeholder: "Jump to a vendor, topic, person, or date",
    autocomplete: "off",
    spellcheck: "false",
    value: initial,
  });
  const list = h("div", { class: "palette-list", id: "palette-list", role: "listbox", "aria-label": "Results" });
  const foot = h(
    "div",
    { class: "palette-foot", "aria-hidden": "true" },
    h("span", {}, kbd("Up"), kbd("Down"), "to move"),
    h("span", {}, kbd("Enter"), "to open"),
    h("span", {}, kbd("Esc"), "to close"),
  );
  const panel = h(
    "div",
    { class: "palette", role: "dialog", "aria-modal": "true", "aria-label": "Command palette" },
    h("div", { class: "palette-search" }, icon("search"), input),
    list,
    foot,
  );
  const root = h("div", { class: "palette-backdrop" }, panel);
  root.addEventListener("pointerdown", (e) => {
    if (e.target === root) closePalette();
  });

  session = {
    root,
    input,
    list,
    items: [],
    active: 0,
    query: "",
    date: null,        // {q, date, label} from /api/dates/parse
    dateSeq: 0,
    dateTimer: null,
    datePending: null, // promise for the lookup of the current text, while it runs
    userMoved: false,  // the user picked a row with the arrows or the mouse
    returnFocus: document.activeElement,
    overlay: registerOverlay({ kind: "palette", el: root, close: () => closePalette() }),
  };

  input.addEventListener("input", () => update());
  input.addEventListener("keydown", onKey);
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault(); // focus stays in the input
      input.focus();
    }
  });
  (document.getElementById("overlays") || document.body).append(root);
  input.focus();
  input.select();
  update();
}

function onKey(e) {
  const s = session;
  if (!s) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    if (!s.items.length) return;
    const step = e.key === "ArrowDown" ? 1 : -1;
    s.userMoved = true;
    setActive((s.active + step + s.items.length) % s.items.length, true);
  } else if (e.key === "Home" && e.ctrlKey) {
    e.preventDefault();
    s.userMoved = true;
    setActive(0, true);
  } else if (e.key === "End" && e.ctrlKey) {
    e.preventDefault();
    s.userMoved = true;
    setActive(s.items.length - 1, true);
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (s.datePending && !s.userMoved) {
      // "oct 28" then Enter right away: wait briefly for the date so Enter jumps to the day
      const wait = new Promise((resolve) => setTimeout(resolve, 400));
      Promise.race([s.datePending, wait]).then(() => {
        if (session === s && s.items[s.active]) choose(s.items[s.active]);
      });
      return;
    }
    const item = s.items[s.active];
    if (item) choose(item);
  }
}

function choose(item) {
  closePalette();
  navigate(item.href);
}

function update() {
  const s = session;
  if (!s) return;
  s.query = s.input.value;
  s.userMoved = false;
  scheduleDateLookup(s.query);
  render();
}

// ---------------------------------------------------------------------------
// Matching
// ---------------------------------------------------------------------------

function norm(text) {
  return String(text ?? "").normalize("NFKD").replace(COMBINING_MARKS, "").toLowerCase().trim();
}

/** Higher is better; -1 when q does not match text at all. */
export function matchScore(q, text) {
  const query = norm(q);
  const t = norm(text);
  if (!query) return 0;
  if (!t) return -1;
  if (t === query) return 100;
  if (t.startsWith(query)) return 90 - Math.min(10, (t.length - query.length) / 4);
  const wordStart = new RegExp(`(^|[\\s\\-_/.(&@[])${query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`);
  if (wordStart.test(t)) return 75;
  const idx = t.indexOf(query);
  if (idx >= 0) return 60 - Math.min(10, idx / 4);
  // initials ("cer" for "Cloud suite rollout") and loose subsequences
  const initials = t.split(/[\s\-_/.]+/).filter(Boolean).map((w) => w[0]).join("");
  if (query.length >= 2 && initials.startsWith(query)) return 55;
  let pos = 0;
  let gaps = 0;
  for (const ch of query) {
    if (ch === " ") continue;
    const found = t.indexOf(ch, pos);
    if (found < 0) return -1;
    gaps += found - pos;
    pos = found + 1;
  }
  return Math.max(1, 30 - gaps);
}

function categoryItems(q) {
  const out = [];
  for (const c of state.categories) {
    let best = matchScore(q, c.name);
    let via = null;
    for (const alias of c.aliases || []) {
      const s = matchScore(q, alias) - 5;
      if (s > best) {
        best = s;
        via = alias;
      }
    }
    if (best < 0) continue;
    if (c.hidden) best -= 15;
    if (c.pinned) best += 3;
    const sub = [c.kind === "vendor" ? "Vendor" : "Topic", via ? `alias ${via}` : null, c.hidden ? "hidden" : null]
      .filter(Boolean).join(", ");
    out.push({
      id: `cat-${c.id}`,
      group: "Categories",
      label: c.name,
      sub,
      score: best,
      lead: h("span", { class: `cat-dot cat-${Number(c.color) || 0}`, "aria-hidden": "true" }),
      href: `#/category/${c.id}`,
    });
  }
  out.sort((a, b) => b.score - a.score || a.label.localeCompare(b.label));
  return out.slice(0, MAX_CATEGORIES);
}

function peopleItems(q) {
  if (!norm(q)) return [];
  const out = [];
  for (const p of state.people) {
    let best = matchScore(q, p.name);
    for (const field of [p.role, p.org, p.email]) {
      if (!field) continue;
      const s = matchScore(q, field) * 0.6;
      if (s > best) best = s;
    }
    if (best < 0) continue;
    if (p.active === false) best -= 20;
    const sub = [p.role, p.org].filter(Boolean).join(", ") + (p.active === false ? " (inactive)" : "");
    out.push({
      id: `person-${p.id}`,
      group: "People",
      label: p.name,
      sub,
      score: best,
      lead: icon("user"),
      href: `#/person/${p.id}`,
    });
  }
  out.sort((a, b) => b.score - a.score || a.label.localeCompare(b.label));
  return out.slice(0, MAX_PEOPLE);
}

function actionItems(q) {
  const query = norm(q);
  const actions = [
    { id: "go-today", label: "Today", sub: state.today ? fmt.weekdayDate(state.today) : "", icon: "sun", href: "#/today" },
    { id: "go-recap", label: "Recap", sub: "This week", icon: "clipboard-list", href: "#/recap" },
    { id: "go-settings", label: "Settings", sub: "", icon: "settings", href: "#/settings" },
    { id: "go-history", label: "History", sub: "", icon: "history", href: "#/history" },
    { id: "go-library", label: "Library", sub: "Vendors and topics", icon: "library", href: "#/library/vendors" },
    { id: "go-people", label: "People", sub: "", icon: "users", href: "#/people" },
  ];
  const out = [];
  for (const a of actions) {
    const score = query ? matchScore(query, a.label) : 0;
    if (query && score < 50) continue;
    out.push({ id: a.id, group: "Actions", label: a.label, sub: a.sub, score, lead: icon(a.icon), href: a.href });
  }
  if (query) out.sort((a, b) => b.score - a.score);
  return out;
}

/** The "Search for" row: always offered for typed text, always last, so Enter opens a page or record first. */
function searchItem(q) {
  return {
    id: "search",
    group: "Actions",
    label: `Search for "${q.trim()}"`,
    sub: "",
    score: 0,
    lead: icon("search"),
    href: `#/search?q=${encodeURIComponent(q.trim())}`,
  };
}

function dateItems(q) {
  const s = session;
  if (!s || !s.date || !s.date.date || norm(s.date.q) !== norm(q)) return [];
  const iso = s.date.date;
  const isToday = iso === state.today;
  return [{
    id: `date-${iso}`,
    group: "Dates",
    label: `Go to ${s.date.label || fmt.weekdayDate(iso)}`,
    sub: isToday ? "Today" : "",
    score: 100,
    lead: icon("calendar"),
    href: `#/day/${iso}`,
  }];
}

function looksLikeDate(q) {
  return /\d/.test(q) || /^(tod|tom|tmr|yes|yd|now|last|next|this|mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)/i.test(q.trim());
}

function scheduleDateLookup(q) {
  const s = session;
  clearTimeout(s.dateTimer);
  const text = q.trim();
  const seq = (s.dateSeq += 1);
  if (!text || !looksLikeDate(text)) {
    s.date = null;
    s.datePending = null;
    return;
  }
  s.datePending = new Promise((resolve) => {
    s.dateTimer = setTimeout(async () => {
      try {
        const r = await get("/api/dates/parse", { q: text });
        if (session === s && seq === s.dateSeq) {
          s.date = r && r.date ? { q: text, date: r.date, label: r.label } : null;
          render();
        }
      } catch {
        // a failed lookup only means no date result
      } finally {
        if (session === s && seq === s.dateSeq) s.datePending = null;
        resolve();
      }
    }, 90);
  });
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function render() {
  const s = session;
  if (!s) return;
  const q = s.query;
  const dates = dateItems(q);
  const groups = [];
  if (dates.length) groups.push(dates);
  if (norm(q)) {
    const cats = categoryItems(q);
    const people = peopleItems(q);
    const actions = actionItems(q);
    // A page whose name was typed (Settings, Recap) comes first unless a record or person matches better.
    const best = Math.max(-1, ...cats.map((c) => c.score), ...people.map((p) => p.score));
    const lead = actions.length > 0 && actions[0].score >= 75 && actions[0].score >= best;
    if (lead) groups.push(actions);
    groups.push(cats, people);
    if (!lead) groups.push(actions);
    groups.push([searchItem(q)]);
  } else {
    groups.push(actionItems(q));
    const pinned = state.categories
      .filter((c) => c.pinned && !c.hidden)
      .map((c) => ({
        id: `cat-${c.id}`,
        group: "Pinned",
        label: c.name,
        sub: c.kind === "vendor" ? "Vendor" : "Topic",
        lead: h("span", { class: `cat-dot cat-${Number(c.color) || 0}`, "aria-hidden": "true" }),
        href: `#/category/${c.id}`,
      }));
    groups.push(pinned);
  }
  const items = groups.flat();
  const prevId = s.items[s.active] && s.items[s.active].id;
  s.items = items;
  const keep = items.findIndex((it) => it.id === prevId);
  s.active = s.userMoved && keep >= 0 ? keep : 0;

  s.list.replaceChildren();
  if (!items.length) {
    s.list.append(h("div", { class: "palette-empty", text: "No matches." }));
    s.input.removeAttribute("aria-activedescendant");
    return;
  }
  let lastGroup = null;
  items.forEach((item, i) => {
    if (item.group !== lastGroup) {
      lastGroup = item.group;
      s.list.append(h("div", { class: "palette-group", role: "presentation", text: item.group }));
    }
    const row = h(
      "div",
      {
        class: ["palette-item", i === s.active && "active"],
        id: `palette-opt-${i}`,
        role: "option",
        "aria-selected": i === s.active ? "true" : "false",
        onPointerdown: (e) => e.preventDefault(),
        onClick: () => choose(item),
        onPointermove: () => {
          if (s.active !== i) {
            s.userMoved = true;
            setActive(i, false);
          }
        },
      },
      item.lead || null,
      h("span", { class: "palette-item-label", text: item.label }),
      item.sub ? h("span", { class: "palette-item-sub", text: item.sub }) : null,
    );
    s.list.append(row);
  });
  setActive(s.active, false);
}

function setActive(index, scroll) {
  const s = session;
  if (!s) return;
  s.active = index;
  const rows = s.list.querySelectorAll(".palette-item");
  rows.forEach((row, i) => {
    const on = i === index;
    row.classList.toggle("active", on);
    row.setAttribute("aria-selected", on ? "true" : "false");
  });
  const row = rows[index];
  if (row) {
    s.input.setAttribute("aria-activedescendant", row.id);
    if (scroll) row.scrollIntoView({ block: "nearest" });
  }
}

/** Exposed for tests: the palette's current item labels. */
export function paletteLabels() {
  return session ? session.items.map((it) => it.label) : [];
}

