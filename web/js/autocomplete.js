// autocomplete.js: token autocomplete for textareas and inputs.
//
// attachTokenAutocomplete(input, {allowCreate, onInsert, submitTypedDate}) watches typing and opens a small list at
// the token being typed:
//   @...      categories (names and aliases; pinned and recent first), plus "Create topic X" and "Create vendor X"
//   wait:...  people (name, role, org; inactive last), plus "Create person X"
//   due:...   quick dates (Today, Tomorrow, Fri, Next Mon, +7) and a month calendar
// Arrow keys move, Enter or Tab inserts the highlighted item, Escape closes. An item is highlighted
// on its own only for a strong match (see STRONG); otherwise Enter and Tab keep their editor meaning.
// With submitTypedDate, Enter on the date a typed due: token already means also submits: the input's form (quick add),
// or the host's own submit function (the record composer, which is not a form).
// The token is only the text that belongs to it, so an insert never touches the rest of the line.
// Focus never leaves the input, and every insert goes through execCommand("insertText") so the
// browser's undo keeps working.
// caretRect(input, pos) is exported for other modules (the editor uses it for Up and Down).

import { h, fmt, addDays, nameKey, parseIso, toIso } from "./util.js";
import { popover, icon, iconButton, toast } from "./ui.js";
import { state, refreshCategories, refreshPeople, resolveCategory, resolvePerson } from "./state.js";
import { post } from "./api.js";
import { formatCategoryToken, formatWaitToken, validName, parseDue, URL_RE, CODE_RE } from "./tokens.js";
import { matchScore } from "./palette.js";

const MAX_ITEMS = 8;
// Recent vendors and topics, one list per install ("daybook.recentCategories.<install id>"): category ids belong to
// one database, and another copy of the app on the same port shares this localStorage.
const RECENT_PREFIX = "daybook.recentCategories.";
// The one list from before install ids. The first install that reads its list on this port takes it over once: that
// is the copy that always used this port, so its recent order carries over. Then it is removed, so no other copy
// takes it.
const RECENT_BEFORE_INSTALL_IDS = "daybook.recentCategories";
let seq = 0;

// ---------------------------------------------------------------------------
// Caret geometry (mirror element with the input's text styles)
// ---------------------------------------------------------------------------

const MIRROR_PROPS = [
  "direction", "boxSizing", "width", "borderTopWidth", "borderRightWidth", "borderBottomWidth", "borderLeftWidth",
  "borderStyle", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "fontStyle", "fontVariant",
  "fontWeight", "fontStretch", "fontSize", "fontSizeAdjust", "lineHeight", "fontFamily", "fontFeatureSettings",
  "textAlign", "textTransform", "textIndent", "letterSpacing", "wordSpacing", "tabSize", "wordBreak",
];
let mirror = null;

/** Caret position inside input at character offset pos: {top, left, height} from the input's top left corner. */
export function caretOffset(input, pos) {
  if (!mirror || !mirror.isConnected) {
    mirror = document.createElement("div");
    mirror.setAttribute("aria-hidden", "true");
    mirror.className = "ac-mirror";
    document.body.append(mirror);
  }
  const cs = getComputedStyle(input);
  const isInput = input.nodeName === "INPUT";
  const style = mirror.style;
  for (const prop of MIRROR_PROPS) style[prop] = cs[prop];
  Object.assign(style, {
    position: "absolute",
    visibility: "hidden",
    top: "0",
    left: "-10000px",
    height: "auto",
    overflow: "hidden",
    whiteSpace: isInput ? "pre" : "pre-wrap",
    overflowWrap: isInput ? "normal" : "break-word",
  });
  if (isInput) style.width = "auto";
  const value = input.value;
  const at = Math.max(0, Math.min(pos, value.length));
  mirror.textContent = value.slice(0, at);
  const span = document.createElement("span");
  span.textContent = value.slice(at) || ".";
  mirror.append(span);
  const fontSize = parseFloat(cs.fontSize) || 15;
  const lineHeight = parseFloat(cs.lineHeight) || fontSize * 1.3;
  return {
    top: span.offsetTop + (parseFloat(cs.borderTopWidth) || 0),
    left: span.offsetLeft + (parseFloat(cs.borderLeftWidth) || 0),
    height: lineHeight,
  };
}

/** Viewport rectangle of the caret at pos (zero width). */
export function caretRect(input, pos) {
  const r = input.getBoundingClientRect();
  const c = caretOffset(input, pos);
  const left = r.left + c.left - input.scrollLeft;
  const top = r.top + c.top - input.scrollTop;
  return { left, right: left, top, bottom: top + c.height, width: 0, height: c.height, x: left, y: top };
}

// ---------------------------------------------------------------------------
// Token context at the caret
// ---------------------------------------------------------------------------

const CAT_CTX = /(?<![A-Za-z0-9_@.])@(\[[^[\]\n]{0,120}|[A-Za-z0-9&_'.-]*)$/;
const WAIT_CTX = /(?<![A-Za-z0-9_])[Ww][Aa][Ii][Tt]:(\[[^[\]\n]{0,120}|[A-Za-z0-9&_'.-]*)$/;
const DUE_CTX = /(?<![A-Za-z0-9_])[Dd][Uu][Ee]:([^\s[\]]*)$/;

function inProtected(value, pos) {
  for (const re of [URL_RE, CODE_RE]) {
    for (const m of value.matchAll(new RegExp(re.source, "g"))) {
      if (m.index < pos && pos <= m.index + m[0].length) return true;
    }
  }
  return false;
}

/**
 * The token being typed at the caret: {type, start, end, query, bracket, text} or null.
 * The token runs past the caret only over its own characters: a bracket token up to its own closing
 * bracket (when no "[" or line break comes first; otherwise it ends at the caret, so the text after it
 * is never part of the token), a plain token over the rest of its word. The query is the whole token,
 * so a word already on the line after "@", "wait:", or "due:" is what the list matches.
 */
export function tokenContext(value, caret) {
  const before = value.slice(0, caret);
  const after = value.slice(caret);
  let m = CAT_CTX.exec(before);
  let type = "category";
  if (!m) {
    m = WAIT_CTX.exec(before);
    type = "wait";
  }
  if (!m) {
    m = DUE_CTX.exec(before);
    type = "due";
  }
  if (!m || inProtected(value, m.index + 1)) return null;
  const raw = m[1];
  const bracket = type !== "due" && raw.startsWith("[");
  let tail;
  if (type === "due") tail = /^[^\s[\]]*/.exec(after)[0];
  else if (bracket) tail = (/^[^[\]\n]*\]/.exec(after) || [""])[0];
  else tail = /^[A-Za-z0-9&_'.-]*/.exec(after)[0];
  const start = m.index;
  const end = caret + tail.length;
  const query = bracket ? raw.slice(1) + tail.replace(/\]$/, "") : raw + tail;
  return { type, start, end, query, bracket, text: value.slice(start, end) };
}

// ---------------------------------------------------------------------------
// Options
// ---------------------------------------------------------------------------

/** localStorage key of this install's recent list, or null with no install id (then no list is kept). */
function recentKey() {
  return state.installId ? RECENT_PREFIX + state.installId : null;
}

function recentIds() {
  const key = recentKey();
  if (!key) return [];
  try {
    let raw = localStorage.getItem(key);
    if (raw == null) raw = takeOverOldList(key);
    const list = JSON.parse(raw || "[]");
    return Array.isArray(list) ? list.map(Number) : [];
  } catch {
    return [];
  }
}

/** This install has no list yet: the list from before install ids becomes its own (see the top), or null. */
function takeOverOldList(key) {
  const old = localStorage.getItem(RECENT_BEFORE_INSTALL_IDS);
  if (old == null) return null;
  localStorage.setItem(key, old);
  localStorage.removeItem(RECENT_BEFORE_INSTALL_IDS);
  return old;
}

function noteRecent(id) {
  const key = recentKey();
  if (!key) return;
  try {
    const list = [Number(id), ...recentIds().filter((x) => x !== Number(id))].slice(0, 20);
    localStorage.setItem(key, JSON.stringify(list));
  } catch {
    // storage unavailable: recent order is a nicety
  }
}

function byName(a, b) {
  return nameKey(a.name).localeCompare(nameKey(b.name));
}

// A suggestion is preselected (so Enter or Tab inserts it) only on a strong match: the exact name, a
// prefix, or the start of a word (palette.matchScore 75 and up). A loose match is listed but waits for
// the arrow keys, so Enter splits the line and Tab indents with the typed text kept as it is.
const STRONG = 75;

function categoryOptions(query, allowCreate) {
  const q = query.trim();
  const key = nameKey(q);
  const recent = recentIds();
  const rank = (c) => {
    const i = recent.indexOf(Number(c.id));
    return i < 0 ? 999 : i;
  };
  const exact = state.categories.find((c) => nameKey(c.name) === key || (c.aliases || []).some((a) => nameKey(a) === key));
  let list;
  if (!q) {
    list = state.categories
      .filter((c) => !c.hidden)
      .map((c) => ({ c, score: 0, strong: false }))
      .sort((a, b) => (b.c.pinned - a.c.pinned) || (rank(a.c) - rank(b.c)) || byName(a.c, b.c));
  } else {
    list = [];
    for (const c of state.categories) {
      if (c.hidden && c !== exact) continue;
      let score = matchScore(q, c.name);
      let best = score;
      let alias = null;
      for (const a of c.aliases || []) {
        const raw = matchScore(q, a);
        if (raw - 2 > score) {
          score = raw - 2;
          best = raw;
          alias = a;
        }
      }
      if (score > 0) list.push({ c, score, alias, strong: best >= STRONG });
    }
    list.sort((a, b) => (b.score - a.score) || (b.c.pinned - a.c.pinned) || (rank(a.c) - rank(b.c)) || byName(a.c, b.c));
  }
  const options = list.slice(0, MAX_ITEMS).map(({ c, alias, strong }) => ({
    kind: "category",
    id: c.id,
    label: c.name,
    hint: alias ? `alias ${alias}` : c.kind === "topic" ? "Topic" : "Vendor",
    color: c.color,
    insert: formatCategoryToken(c.name),
    strong,
  }));
  if (q && !exact && allowCreate && validName(q)) {
    // A vendor needs no folder: either kind can be made here (never preselected, see update)
    for (const catKind of ["topic", "vendor"]) {
      options.push({ kind: "create-category", catKind, name: q, label: `Create ${catKind} ${q}`, create: true });
    }
  }
  return options;
}

function personOptions(query, allowCreate) {
  const q = query.trim();
  const key = nameKey(q);
  const exact = state.people.find((p) => nameKey(p.name) === key);
  const list = [];
  for (const p of state.people) {
    const byNameScore = q ? matchScore(q, p.name) : 0;
    let score = byNameScore;
    if (q) {
      score = Math.max(score, matchScore(q, p.role || "") - 20, matchScore(q, p.org || "") - 20);
      if (score <= 0) continue;
    }
    // Only the name counts as a strong match: a role or org match is listed but never preselected.
    list.push({ p, score, strong: Boolean(q) && byNameScore >= STRONG });
  }
  list.sort((a, b) => (Number(b.p.active !== false) - Number(a.p.active !== false)) || (b.score - a.score) || byName(a.p, b.p));
  const options = list.slice(0, MAX_ITEMS).map(({ p, strong }) => ({
    kind: "person",
    id: p.id,
    label: p.name,
    hint: [p.role, p.org].filter(Boolean).join(", ") + (p.active === false ? " (inactive)" : ""),
    inactive: p.active === false,
    insert: formatWaitToken(p.name),
    strong,
  }));
  if (q && !exact && allowCreate && validName(q)) {
    options.push({ kind: "create-person", name: q.trim(), label: `Create person ${q.trim()}`, create: true });
  }
  return options;
}

function dueOptions(query) {
  const today = state.today || toIso(new Date());
  const options = [];
  const typed = query ? parseDue(query, today) : null;
  if (typed) {
    // The date the typed text means: the only one Enter or Tab inserts without the arrow keys.
    options.push({ kind: "date", iso: typed, label: fmt.dateShort(typed), hint: `due:${query}`, insert: `due:${typed}`, strong: true });
  }
  const quick = [
    ["Today", today],
    ["Tomorrow", addDays(today, 1)],
    ["Fri", parseDue("fri", today)],
    ["Next Mon", parseDue("mon", today)],
    ["In 1 week", addDays(today, 7)],
  ];
  for (const [label, iso] of quick) {
    if (iso === typed) continue;
    options.push({ kind: "date", iso, label, hint: fmt.dateShort(iso), insert: `due:${iso}` });
  }
  return { options, typed, today };
}

// ---------------------------------------------------------------------------
// Attach
// ---------------------------------------------------------------------------

const LIST_LABELS = { category: "Categories", wait: "People", due: "Due dates" };
const MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

function monthStart(iso) {
  return `${String(iso).slice(0, 7)}-01`;
}

function shiftMonth(firstIso, n) {
  const d = parseIso(firstIso);
  return toIso(new Date(d.getFullYear(), d.getMonth() + n, 1));
}

function colorClass(color) {
  const n = Number(color);
  return `cat-${Number.isInteger(n) && n >= 0 && n <= 9 ? n : 0}`;
}

/**
 * Token autocomplete on a textarea or text input.
 * opts {allowCreate = true (offer "Create topic X", "Create vendor X" and "Create person X"), onInsert({type, text}),
 *       submitTypedDate = false (a one-line form such as quick add: Enter on the date a typed due: token already means,
 *       the first item, puts it in and submits input.form, so one Enter adds the task; any other item, Tab, or a click
 *       only puts it in. A function instead of true is called once, after the date is put in, in place of the form's
 *       submit: for a one-line box that is not a form, such as the record composer)}
 * Returns {detach(), close(), isOpen()}.
 */
export function attachTokenAutocomplete(input, opts = {}) {
  const allowCreate = opts.allowCreate !== false;
  const submitTypedDate = typeof opts.submitTypedDate === "function"
    ? opts.submitTypedDate : Boolean(opts.submitTypedDate);
  const listId = `ac-list-${(seq += 1)}`;
  let pop = null;
  let ctx = null;
  let options = [];
  let active = -1;
  let inserting = false;
  let busy = false;
  let viewMonth = null;
  let picked = null;

  input.setAttribute("aria-autocomplete", "list");

  const anchor = {
    getBoundingClientRect: () => caretRect(input, ctx ? ctx.start : input.selectionStart || 0),
    focus: () => input.focus({ preventScroll: true }),
  };

  function isOpen() {
    return Boolean(pop && !pop.closed);
  }

  function reset() {
    pop = null;
    ctx = null;
    options = [];
    active = -1;
    viewMonth = null;
    picked = null;
    input.removeAttribute("aria-controls");
    input.removeAttribute("aria-activedescendant");
  }

  function close() {
    const p = pop;
    reset();
    if (p && !p.closed) p.close({ reason: "close" });
  }

  function update(openIfClosed) {
    if (busy) return;
    if (input.selectionStart !== input.selectionEnd || document.activeElement !== input) {
      close();
      return;
    }
    const next = tokenContext(input.value, input.selectionStart);
    if (!next || (!isOpen() && !openIfClosed)) {
      if (!next) close();
      return;
    }
    const moved = !ctx || ctx.type !== next.type || ctx.start !== next.start;
    ctx = next;
    if (ctx.type === "category") options = categoryOptions(ctx.query, allowCreate);
    else if (ctx.type === "wait") options = personOptions(ctx.query, allowCreate);
    else {
      const d = dueOptions(ctx.query);
      options = d.options;
      picked = d.typed;
      if (moved || !viewMonth || d.typed) viewMonth = monthStart(d.typed || d.today);
    }
    if (!options.length) {
      close();
      return;
    }
    // Preselect only a strong match (never Create): with nothing active, Enter splits and Tab indents.
    active = options[0].strong ? 0 : -1;
    render();
  }

  function optionEl(o, i) {
    let lead;
    if (o.kind === "category") lead = h("span", { class: ["cat-dot", colorClass(o.color)] });
    else if (o.create) lead = icon("plus", { size: 14 });
    else lead = icon(o.kind === "person" ? "user" : "calendar", { size: 14 });
    return h(
      "div",
      {
        class: ["ac-item", i === active && "active", o.create && "ac-create", o.inactive && "inactive"],
        role: "option",
        id: `${listId}-${i}`,
        "aria-selected": i === active ? "true" : "false",
        onMousedown: (e) => e.preventDefault(),
        onMousemove: () => {
          if (active !== i) setActive(i);
        },
        onClick: () => choose(i),
      },
      lead,
      h("span", { class: "ac-label", text: o.label }),
      o.hint ? h("span", { class: "ac-hint", text: o.hint }) : null,
    );
  }

  function calendar() {
    const first = parseIso(viewMonth);
    const today = state.today || toIso(new Date());
    const nav = (n) => () => {
      viewMonth = shiftMonth(viewMonth, n);
      render();
    };
    const prev = iconButton("chevron-left", "Previous month", nav(-1), { small: true });
    const next = iconButton("chevron-right", "Next month", nav(1), { small: true });
    prev.tabIndex = -1;
    next.tabIndex = -1;
    const grid = h("div", { class: "ac-cal-grid" });
    for (const wd of ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]) grid.append(h("span", { class: "ac-cal-wd", text: wd }));
    let iso = addDays(viewMonth, -first.getDay());
    for (let i = 0; i < 42; i += 1) {
      const d = parseIso(iso);
      const cellIso = iso;
      grid.append(h("button", {
        type: "button",
        tabindex: "-1",
        class: ["ac-cal-day", d.getMonth() !== first.getMonth() && "other", cellIso === today && "today",
          cellIso === picked && "selected"],
        "aria-label": fmt.weekdayDate(cellIso),
        dataset: { iso: cellIso },
        text: String(d.getDate()),
        onClick: () => replaceToken(`due:${cellIso}`),
      }));
      iso = addDays(iso, 1);
    }
    return h(
      "div",
      { class: "ac-cal", onMousedown: (e) => e.preventDefault() },
      h("div", { class: "ac-cal-head" }, prev,
        h("span", { class: "ac-cal-title", text: `${MONTHS_LONG[first.getMonth()]} ${first.getFullYear()}` }), next),
      grid,
    );
  }

  function render() {
    const list = h("div", { class: "ac-list", id: listId, role: "listbox", "aria-label": LIST_LABELS[ctx.type] });
    options.forEach((o, i) => list.append(optionEl(o, i)));
    const content = [list];
    if (ctx.type === "due") content.push(calendar());
    if (!isOpen()) {
      pop = popover(anchor, content, {
        placement: "bottom-start",
        focus: false,
        className: `ac-pop ac-${ctx.type}`,
        role: "presentation",
        kind: "popover",
        onClose: () => {
          if (pop && pop.closed) reset();
        },
      });
      pop.el.addEventListener("mousedown", (e) => e.preventDefault());
    } else {
      pop.el.className = `popover ac-pop ac-${ctx.type}`;
      pop.el.replaceChildren(...content);
      pop.reposition();
    }
    input.setAttribute("aria-controls", listId);
    syncActive();
  }

  function syncActive() {
    if (!isOpen()) return;
    pop.el.querySelectorAll(".ac-item").forEach((el, i) => {
      el.classList.toggle("active", i === active);
      el.setAttribute("aria-selected", i === active ? "true" : "false");
    });
    if (active >= 0) {
      input.setAttribute("aria-activedescendant", `${listId}-${active}`);
      const el = pop.el.querySelector(`#${listId}-${active}`);
      if (el) el.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function setActive(i) {
    active = i;
    syncActive();
  }

  function move(delta) {
    const n = options.length;
    if (!n) return;
    if (active < 0) setActive(delta > 0 ? 0 : n - 1);
    else setActive((active + delta + n) % n);
  }

  function replaceRange(start, end, text) {
    const after = input.value.slice(end);
    const insertText = !after || /^[^\s.,;:!?)\]]/.test(after) ? `${text} ` : text;
    if (document.activeElement !== input) input.focus({ preventScroll: true });
    input.setSelectionRange(start, end);
    inserting = true;
    let ok = false;
    try {
      ok = document.execCommand("insertText", false, insertText);
    } catch {
      ok = false;
    }
    if (!ok || input.value.slice(start, start + insertText.length) !== insertText) {
      input.setRangeText(insertText, start, end, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    inserting = false;
    const caret = start + insertText.length;
    input.setSelectionRange(caret, caret);
  }

  function replaceToken(text) {
    const current = tokenContext(input.value, input.selectionStart) || ctx;
    if (!current) return;
    const type = current.type;
    close();
    replaceRange(current.start, current.end, text);
    if (typeof opts.onInsert === "function") opts.onInsert({ type, text });
  }

  function choose(i) {
    const o = options[i];
    if (!o || !ctx || busy) return;
    if (o.kind === "create-category") createCategory(o.name, o.catKind);
    else if (o.kind === "create-person") createPerson(o.name);
    else {
      if (o.kind === "category") noteRecent(o.id);
      replaceToken(o.insert);
    }
  }

  async function createThen(make, after) {
    const snap = { start: ctx.start, text: ctx.text };
    close();
    busy = true;
    let token = null;
    try {
      token = await make();
    } finally {
      busy = false;
    }
    if (!token || document.activeElement !== input) return;
    if (input.value.slice(snap.start, snap.start + snap.text.length) !== snap.text) return;
    replaceRange(snap.start, snap.start + snap.text.length, token);
    if (typeof opts.onInsert === "function") opts.onInsert({ type: after, text: token });
  }

  /** A new vendor or topic (kind) named name, then its tag in place of the one being typed. */
  function createCategory(name, kind) {
    return createThen(async () => {
      let cat = null;
      try {
        cat = await post("/api/categories", { name, kind }, { quiet: true });
      } catch (err) {
        if (!err || err.status !== 409) {
          toast((err && err.message) || `Could not create the ${kind}.`, { kind: "error" });
          return null;
        }
      }
      try {
        await refreshCategories();
      } catch {
        // the token still saves by name; the chip resolves on the next refresh
      }
      const found = cat && cat.name ? cat : resolveCategory(name);
      if (!found) return null;
      noteRecent(found.id);
      return formatCategoryToken(found.name);
    }, "category");
  }

  function createPerson(name) {
    return createThen(async () => {
      let person = null;
      try {
        person = await post("/api/people", { name }, { quiet: true });
      } catch (err) {
        if (!err || err.status !== 409) {
          toast((err && err.message) || "Could not add the person.", { kind: "error" });
          return null;
        }
      }
      try {
        await refreshPeople();
      } catch {
        // the token still saves by name
      }
      const found = person && person.name ? person : resolvePerson(name);
      return found ? formatWaitToken(found.name) : null;
    }, "wait");
  }

  function onKeyDown(e) {
    if (!isOpen() || e.isComposing) return;
    const plain = !(e.shiftKey || e.ctrlKey || e.altKey || e.metaKey);
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && plain) {
      e.preventDefault();
      e.stopImmediatePropagation();
      move(e.key === "ArrowDown" ? 1 : -1);
    } else if ((e.key === "Enter" || e.key === "Tab") && plain) {
      const o = options[active];
      if (!o || (e.key === "Enter" && o.insert && o.insert === ctx.text)) {
        close();
        return;
      }
      e.preventDefault();
      e.stopImmediatePropagation();
      // The typed text already means this date: no choice is left, so Enter also does the form's own Enter, or the
      // host's submit function. The event is stopped above, so the host's own Enter handler does not submit again.
      const typed = e.key === "Enter" && submitTypedDate && ctx.type === "due" && o.kind === "date" && picked
        && o.iso === picked;
      const form = typed && submitTypedDate === true ? input.form : null;
      choose(active);
      if (typed && typeof submitTypedDate === "function") submitTypedDate();
      else if (form) form.requestSubmit();
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    } else if ((e.key === "PageDown" || e.key === "PageUp") && ctx && ctx.type === "due") {
      e.preventDefault();
      e.stopImmediatePropagation();
      viewMonth = shiftMonth(viewMonth, e.key === "PageDown" ? 1 : -1);
      render();
    } else if (!plain && e.key !== "Shift") {
      close();
    }
  }

  function onInput() {
    if (!inserting) update(true);
  }

  function onCaretMove(e) {
    if (!isOpen()) return;
    if (e.type === "keyup" && !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    update(false);
  }

  function onBlur() {
    setTimeout(() => {
      if (document.activeElement !== input && !busy) close();
    }, 0);
  }

  // Capture phase: runs before the host's own key handlers on the same input, whatever the order of attaching.
  input.addEventListener("keydown", onKeyDown, true);
  input.addEventListener("input", onInput);
  input.addEventListener("keyup", onCaretMove);
  input.addEventListener("click", onCaretMove);
  input.addEventListener("blur", onBlur);

  return {
    close,
    isOpen,
    detach() {
      close();
      input.removeEventListener("keydown", onKeyDown, true);
      input.removeEventListener("input", onInput);
      input.removeEventListener("keyup", onCaretMove);
      input.removeEventListener("click", onCaretMove);
      input.removeEventListener("blur", onBlur);
      input.removeAttribute("aria-autocomplete");
    },
  };
}
