// tokens.js: the capture syntax (an exact mirror of daybook/parse.py) and inline rendering.
//
// A block body is raw text with a structural prefix ("[ ] ", "[x] ", "[-] ", "# ", "## ", "### ")
// and tokens: @Name or @[Multi word] (category), wait:Name or wait:[Multi word] (person),
// due:<expr> (date). Tokens inside URLs and `code` spans are ignored. parseBlock() returns the
// same kind, level, status, prefix length, and tokens as parse.parse_block (offsets are JS
// string indices). renderInline() builds DOM nodes (never HTML strings) for the rendered view.
// There a tag that names no vendor or topic yet is a button whose menu creates either one.

import { state, resolveCategoryToken, resolvePerson, refreshCategories } from "./state.js";
import { h, fmt, copyText, localTodayIso } from "./util.js";
import { chip, catChip, dueChip, waitChip, menu, toast, BAD_DUE_TITLE } from "./ui.js";
import { post } from "./api.js";

// Python's \s for str patterns (str.isspace), written as a character-class body.
const WS = "\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";

export const NAME_WORD = "[A-Za-z0-9](?:[A-Za-z0-9&_'.\\-]*[A-Za-z0-9])?";
const NAME_BRACKET = "\\[([^\\[\\]\\n]{1,120})\\]";

export const CATEGORY_RE = new RegExp(`(?<![A-Za-z0-9_@.])@(?:${NAME_BRACKET}|(${NAME_WORD}))`, "g");
export const WAIT_RE = new RegExp(`(?<![A-Za-z0-9_])[Ww][Aa][Ii][Tt]:(?:${NAME_BRACKET}|(${NAME_WORD}))`, "g");
export const DUE_RE = new RegExp(`(?<![A-Za-z0-9_])[Dd][Uu][Ee]:([^${WS}\\[\\]]*[^${WS}\\[\\].,;:!?)])`, "g");
export const TASK_RE = /^\[([ xX-])\][ \t]/;
export const HEADING_RE = /^(#{1,3})[ \t]+/;
export const URL_RE = new RegExp(`https?://[^${WS}<>"'\`]+`, "g");
export const CODE_RE = /`[^`\n]+`/g;
/** ServiceNow numbers and ERP-style PO- / REQ- numbers (ID chips). */
export const ID_RE = /\b(?:(?:CNTR|RITM|REQ|INC|CHG|SCTASK|CTASK)\d{5,}|(?:PO|REQ)-\d+)\b/g;
const SNOW_ID_RE = /^(?:CNTR|RITM|REQ|INC|CHG|SCTASK|CTASK)\d/;

const NAME_WORD_FULL = new RegExp(`^(?:${NAME_WORD})$`);
const STRIP_RE = new RegExp(`^[${WS}]+|[${WS}]+$`, "g");
const WS_RUN_RE = new RegExp(`[${WS}]+`);
const WS_CHAR_RE = new RegExp(`^[${WS}]$`);
const PUNCT_RE = /^[\p{P}\p{S}]$/u;
const ND_RE = /^\p{Nd}$/u;

export const TASK_MARKS = { " ": "open", x: "done", X: "done", "-": "dropped" };
export const STATUS_MARKS = { open: "[ ] ", done: "[x] ", dropped: "[-] " };

// ---------------------------------------------------------------------------
// Python string helpers
// ---------------------------------------------------------------------------

/** str.strip() with Python's whitespace set. */
export function pyStrip(s) {
  return String(s ?? "").replace(STRIP_RE, "");
}

function pyRstrip(s) {
  return String(s ?? "").replace(new RegExp(`[${WS}]+$`), "");
}

/** text.collapse_ws: " ".join(text.split()). */
export function collapseWs(s) {
  return String(s ?? "").split(WS_RUN_RE).filter(Boolean).join(" ");
}

function isWs(ch) {
  return !ch || WS_CHAR_RE.test(ch);
}

function codePointLength(s) {
  return Array.from(String(s ?? "")).length;
}

// int() over Unicode decimal digits (Python's \d matches every Nd digit).
function digitValue(ch) {
  const cp = ch.codePointAt(0);
  if (cp >= 48 && cp <= 57) return cp - 48;
  let start = cp;
  while (start > 0 && ND_RE.test(String.fromCodePoint(start - 1))) start -= 1;
  return (cp - start) % 10;
}

function pyInt(s) {
  let n = 0;
  for (const ch of s) n = n * 10 + digitValue(ch);
  return n;
}

// ---------------------------------------------------------------------------
// Parsing
// ---------------------------------------------------------------------------

function spansOf(re, body) {
  const out = [];
  for (const m of body.matchAll(new RegExp(re.source, "g"))) out.push([m.index, m.index + m[0].length]);
  return out;
}

function protectedSpans(body) {
  return spansOf(URL_RE, body).concat(spansOf(CODE_RE, body));
}

/** All tokens at or after start, in order, ignoring URLs and `code`, no overlaps (parse.find_tokens). */
export function findTokens(body, start = 0) {
  const text = body == null ? "" : String(body);
  const spans = protectedSpans(text);
  const free = (a, b) => !spans.some(([s, e]) => s < b && a < e);
  const found = [];
  const scan = (re, type) => {
    const rx = new RegExp(re.source, "g");
    rx.lastIndex = start;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const a = m.index;
      const b = a + m[0].length;
      if (!free(a, b)) continue;
      if (type === "due") {
        found.push({ type, start: a, end: b, value: m[1], bracketed: false });
      } else {
        const bracketed = m[1] !== undefined;
        const value = pyStrip(bracketed ? m[1] : m[2]);
        if (value) found.push({ type, start: a, end: b, value, bracketed });
      }
    }
  };
  scan(CATEGORY_RE, "category");
  scan(WAIT_RE, "wait");
  scan(DUE_RE, "due");
  found.sort((x, y) => x.start - y.start || y.end - x.end);
  const result = [];
  let lastEnd = -1;
  for (const t of found) {
    if (t.start >= lastEnd) {
      result.push(t);
      lastEnd = t.end;
    }
  }
  return result;
}

/** {kind: "bullet" | "heading" | "task", level, status, prefixLen, tokens} like parse.parse_block. */
export function parseBlock(body) {
  const text = body == null ? "" : String(body);
  let kind = "bullet";
  let level = 0;
  let status = null;
  let prefixLen = 0;
  let m = TASK_RE.exec(text);
  if (m) {
    kind = "task";
    status = TASK_MARKS[m[1]];
    prefixLen = m[0].length;
  } else {
    m = HEADING_RE.exec(text);
    if (m) {
      kind = "heading";
      level = m[1].length;
      prefixLen = m[0].length;
    }
  }
  return { kind, level, status, prefixLen, tokens: findTokens(text, prefixLen) };
}

export function categoryValues(parsed) {
  return parsed.tokens.filter((t) => t.type === "category").map((t) => t.value);
}

export function waitValue(parsed) {
  const t = parsed.tokens.find((x) => x.type === "wait");
  return t ? t.value : null;
}

export function dueValue(parsed) {
  const t = parsed.tokens.find((x) => x.type === "due");
  return t ? t.value : null;
}

/** Body without its task or heading prefix. */
export function stripPrefix(body) {
  const text = body == null ? "" : String(body);
  return text.slice(parseBlock(text).prefixLen);
}

// ---------------------------------------------------------------------------
// Token formatting and resolution
// ---------------------------------------------------------------------------

export function isWordName(name) {
  return NAME_WORD_FULL.test(String(name ?? ""));
}

/** "Quillstream" -> "@Quillstream"; "Cloud suite rollout" -> "@[Cloud suite rollout]". */
export function formatCategoryToken(name) {
  return isWordName(name) ? `@${name}` : `@[${name}]`;
}

/** Always bracketed: "wait:[Pat Lee]", "wait:[AP]". */
export function formatWaitToken(name) {
  return `wait:[${name}]`;
}

/** Category and person names must fit inside a bracketed token. */
export function validName(name) {
  const s = pyStrip(name);
  const n = codePointLength(s);
  return n > 0 && n <= 120 && !/[\[\]\n\r]/.test(s);
}

/** parse.resolve_category_value: [canonical name | null, leftover suffix] with the possessive fallback. */
export function resolveCategoryValue(value, lookup) {
  const canonical = lookup(value);
  if (canonical) return [canonical, ""];
  if (value.toLowerCase().endsWith("'s") && codePointLength(value) > 2) {
    const base = lookup(value.slice(0, -2));
    if (base) return [base, value.slice(-2)];
  }
  return [null, ""];
}

// ---------------------------------------------------------------------------
// Body edits (parse.set_task_status, make_task_body, set_due, set_wait)
// ---------------------------------------------------------------------------

export function setTaskStatus(body, status) {
  if (!STATUS_MARKS[status]) throw new Error(`unknown task status ${status}`);
  const text = body == null ? "" : String(body);
  const m = TASK_RE.exec(text);
  return STATUS_MARKS[status] + (m ? text.slice(m[0].length) : text);
}

export function makeTaskBody(text) {
  const s = pyStrip(text);
  if (TASK_RE.test(s)) return s;
  if (/^\[[ xX-]\]$/.test(s)) return `${s} `;
  return `[ ] ${s}`;
}

function removeSpan(body, start, end) {
  let before = body.slice(0, start);
  let after = body.slice(end);
  if (before.endsWith(" ") && (after.startsWith(" ") || !after)) before = before.slice(0, -1);
  else if (!pyStrip(before) && after.startsWith(" ")) after = after.slice(1);
  return before + after;
}

export function setDue(body, dueIso) {
  const text = body == null ? "" : String(body);
  const tok = parseBlock(text).tokens.find((t) => t.type === "due");
  if (dueIso) {
    const next = `due:${dueIso}`;
    if (tok) return text.slice(0, tok.start) + next + text.slice(tok.end);
    return pyStrip(text) ? `${pyRstrip(text)} ${next}` : next;
  }
  return tok ? removeSpan(text, tok.start, tok.end) : text;
}

export function setWait(body, name) {
  const text = body == null ? "" : String(body);
  const tok = parseBlock(text).tokens.find((t) => t.type === "wait");
  if (name) {
    const next = formatWaitToken(name);
    if (tok) return text.slice(0, tok.start) + next + text.slice(tok.end);
    return pyStrip(text) ? `${pyRstrip(text)} ${next}` : next;
  }
  return tok ? removeSpan(text, tok.start, tok.end) : text;
}

// ---------------------------------------------------------------------------
// Dates (dates.parse_iso and dates.parse_due)
// ---------------------------------------------------------------------------

const WEEKDAY_WORDS = {
  mon: 0, monday: 0,
  tue: 1, tues: 1, tuesday: 1,
  wed: 2, weds: 2, wednesday: 2,
  thu: 3, thur: 3, thurs: 3, thursday: 3,
  fri: 4, friday: 4,
  sat: 5, saturday: 5,
  sun: 6, sunday: 6,
};

const MONTH_DAYS = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

/** Python date(y, m, d).isoformat(), or null where date() would raise. */
function isoOf(y, m, d) {
  if (!(y >= 1 && y <= 9999 && m >= 1 && m <= 12 && d >= 1)) return null;
  const last = MONTH_DAYS[m - 1] + (m === 2 && isLeap(y) ? 1 : 0);
  if (d > last) return null;
  return `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

function isLeap(y) {
  return (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
}

function dayNumber(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(Date.UTC(2000, m - 1, d));
  dt.setUTCFullYear(y, m - 1, d);
  return Math.round(dt.getTime() / 86400000);
}

function fromDayNumber(n) {
  const dt = new Date(n * 86400000);
  return isoOf(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate());
}

function shift(iso, days) {
  return fromDayNumber(dayNumber(iso) + days);
}

/** Python weekday (Monday 0) of an ISO date. */
function pyWeekday(iso) {
  return (((dayNumber(iso) + 3) % 7) + 7) % 7; // 1970-01-01 was a Thursday (3)
}

/** dates.parse_iso for text: "2026-11-03" (or a longer ISO timestamp) -> ISO date, else null. */
const ISO_PREFIX_RE = new RegExp(`^[${WS}]*(\\p{Nd}{4})-(\\p{Nd}{1,2})-(\\p{Nd}{1,2})`, "u");

export function parseIsoDate(value) {
  const m = ISO_PREFIX_RE.exec(String(value ?? ""));
  return m ? isoOf(pyInt(m[1]), pyInt(m[2]), pyInt(m[3])) : null;
}

function closestYear(month, day, base) {
  const year = Number(base.slice(0, 4));
  let best = null;
  for (const y of [year - 1, year, year + 1]) {
    const cand = isoOf(y, month, day);
    if (!cand) continue;
    if (best === null) {
      best = cand;
      continue;
    }
    const gap = Math.abs(dayNumber(cand) - dayNumber(base));
    const bestGap = Math.abs(dayNumber(best) - dayNumber(base));
    if (gap < bestGap || (gap === bestGap && cand > best)) best = cand;
  }
  return best;
}

function fullYear(text) {
  const year = pyInt(text);
  return year < 100 ? 2000 + year : year;
}

function parseCommon(s, base) {
  let m = /^(\p{Nd}{4})-(\p{Nd}{1,2})-(\p{Nd}{1,2})$/u.exec(s);
  if (m) return isoOf(pyInt(m[1]), pyInt(m[2]), pyInt(m[3]));
  m = /^(\p{Nd}{1,2})\/(\p{Nd}{1,2})(?:\/(\p{Nd}{2}|\p{Nd}{4}))?$/u.exec(s);
  if (m) {
    const month = pyInt(m[1]);
    const day = pyInt(m[2]);
    if (m[3]) return isoOf(fullYear(m[3]), month, day);
    return closestYear(month, day, base);
  }
  if (["today", "tod", "now"].includes(s)) return base;
  if (["tomorrow", "tom", "tmrw", "tmr", "tmw"].includes(s)) return shift(base, 1);
  if (["yesterday", "yday", "yest"].includes(s)) return shift(base, -1);
  m = /^([+-])(\p{Nd}{1,3})([dw]?)$/u.exec(s);
  if (m) {
    const n = pyInt(m[2]) * (m[3] === "w" ? 7 : 1);
    return shift(base, m[1] === "+" ? n : -n);
  }
  return null;
}

/**
 * dates.parse_due: "2026-11-16", "11/16", "11/16/26", "today", "tomorrow", "+3", "+2w", "fri" ... -> ISO or null.
 * base defaults to the app's today. A weekday means its next occurrence strictly after base.
 */
export function parseDue(expr, base) {
  if (expr == null) return null;
  const baseIso = parseIsoDate(base) || state.today || localTodayIso();
  const s = pyStrip(String(expr)).toLowerCase().replace(/[.,;:!?)]+$/, "");
  if (!s) return null;
  const d = parseCommon(s, baseIso);
  if (d) return d;
  if (Object.prototype.hasOwnProperty.call(WEEKDAY_WORDS, s)) {
    const delta = (WEEKDAY_WORDS[s] - pyWeekday(baseIso) + 7) % 7;
    return shift(baseIso, delta || 7);
  }
  return null;
}

/** ISO date of a stored due value ("2026-11-06"), or null when it is not a normalized date. */
export function dueIso(value) {
  return /^\p{Nd}{4}-\p{Nd}{2}-\p{Nd}{2}$/u.test(String(value ?? "")) ? parseIsoDate(value) : null;
}

// ---------------------------------------------------------------------------
// Plain renderings (parse.display_text, parse.search_text)
// ---------------------------------------------------------------------------

function renderPlain(body, tags, due, wait) {
  const text = body == null ? "" : String(body);
  const parsed = parseBlock(text);
  const pieces = [];
  let pos = parsed.prefixLen;
  for (const t of parsed.tokens) {
    pieces.push(text.slice(pos, t.start));
    if (t.type === "category") {
      pieces.push(tags === "name" ? t.value : formatCategoryToken(t.value));
    } else if (t.type === "wait") {
      if (wait === "name") pieces.push(t.value);
    } else if (t.type === "due") {
      const d = dueIso(t.value);
      if (due === "name") pieces.push(d ? `${t.value} ${fmt.date(d)}` : t.value);
      else if (d === null) pieces.push(text.slice(t.start, t.end));
    }
    pos = t.end;
  }
  pieces.push(text.slice(pos));
  return collapseWs(pieces.join(""));
}

/** One-line plain text: no prefix, tags as names, due and wait tokens removed. */
export function displayText(body) {
  return renderPlain(body, "name", "drop", "drop");
}

/** Text the search index holds: tags and people as names, due as ISO plus "Nov 16, 2026". */
export function searchText(body) {
  return renderPlain(body, "name", "name", "name");
}

// ---------------------------------------------------------------------------
// Inline rendering
// ---------------------------------------------------------------------------

/** The ServiceNow base URL from settings when it is a usable http(s) URL, else null. */
export function serviceNowBase() {
  const raw = String((state.settings && state.settings.servicenow_base_url) || "").trim();
  if (!raw) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  } catch {
    return null;
  }
  return raw.replace(/\/+$/, "");
}

/** Search URL for a ServiceNow number, or null when no base URL is set or it is not a ServiceNow number. */
export function serviceNowUrl(number) {
  const base = serviceNowBase();
  if (!base || !SNOW_ID_RE.test(String(number))) return null;
  return `${base}/now/nav/ui/search?q=${encodeURIComponent(number)}`;
}

function urlEnd(body, start, end) {
  // Trailing sentence punctuation is shown as text, not as part of the link.
  let e = end;
  while (e > start + 8) {
    const ch = body[e - 1];
    const url = body.slice(start, e);
    if (".,;:!?".includes(ch)) e -= 1;
    else if (ch === ")" && url.split("(").length < url.split(")").length) e -= 1;
    else break;
  }
  return e;
}

/** Ordered atoms (tokens, code, URLs) and text runs between them, from the prefix on. */
function buildItems(body, parsed) {
  const atoms = parsed.tokens.map((t) => ({ kind: "token", start: t.start, end: t.end, token: t }));
  for (const [s, e] of spansOf(CODE_RE, body)) atoms.push({ kind: "code", start: s, end: e });
  for (const [s, e] of spansOf(URL_RE, body)) atoms.push({ kind: "url", start: s, end: urlEnd(body, s, e) });
  atoms.sort((a, b) => a.start - b.start || b.end - a.end);
  const items = [];
  let pos = parsed.prefixLen;
  for (const a of atoms) {
    if (a.start < pos) continue;
    if (a.start > pos) pushText(items, body, pos, a.start);
    items.push(a);
    pos = a.end;
  }
  if (pos < body.length) pushText(items, body, pos, body.length);
  return items;
}

function pushText(items, body, a, b) {
  const text = body.slice(a, b);
  let last = 0;
  for (const m of text.matchAll(new RegExp(ID_RE.source, "g"))) {
    if (m.index > last) pushDelims(items, body, a + last, a + m.index);
    items.push({ kind: "id", start: a + m.index, end: a + m.index + m[0].length });
    last = m.index + m[0].length;
  }
  if (last < text.length) pushDelims(items, body, a + last, b);
}

// **bold** and _italic_ delimiters, with flanking rules so snake_case and "2 ** 3" stay literal.
function pushDelims(items, body, a, b) {
  const text = body.slice(a, b);
  const loose = (c) => isWs(c) || PUNCT_RE.test(c);
  let last = 0;
  for (const m of text.matchAll(/\*+|_+/g)) {
    const run = m[0];
    const ch = run[0];
    if (!((ch === "*" && run.length === 2) || (ch === "_" && run.length === 1))) continue;
    const start = a + m.index;
    const end = start + run.length;
    const prev = start > 0 ? body[start - 1] : " ";
    const next = end < body.length ? body[end] : " ";
    let canOpen = !isWs(next);
    let canClose = !isWs(prev);
    if (ch === "_") {
      canOpen = canOpen && loose(prev);
      canClose = canClose && loose(next);
    }
    if (m.index > last) items.push({ kind: "text", start: a + last, end: start });
    items.push({ kind: "delim", ch, start, end, canOpen, canClose });
    last = m.index + run.length;
  }
  if (last < text.length) items.push({ kind: "text", start: a + last, end: b });
}

function pairDelims(items) {
  const stack = [];
  items.forEach((it, i) => {
    if (it.kind !== "delim") return;
    if (it.canClose) {
      let j = stack.length - 1;
      while (j >= 0 && items[stack[j]].ch !== it.ch) j -= 1;
      if (j >= 0) {
        items[stack[j]].pair = i;
        it.pair = stack[j];
        it.closer = true;
        stack.length = j;
        return;
      }
    }
    if (it.canOpen) stack.push(i);
  });
}

function mapNode(ctx, node, start, end, atomic) {
  if (ctx.offsets) ctx.offsets.set(node, { start, end, atomic });
}

function textNode(ctx, body, start, end) {
  const node = document.createTextNode(body.slice(start, end));
  mapNode(ctx, node, start, end, false);
  return node;
}

function idChip(text, start, end, ctx) {
  const url = ctx.links ? serviceNowUrl(text) : null;
  let el;
  if (url) {
    el = chip(text, { kind: "id", href: url, title: `Open ${text} in ServiceNow (the number is copied too)` });
    el.target = "_blank";
    el.rel = "noopener noreferrer";
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      copyText(text);
    });
  } else {
    el = chip(text, {
      kind: "id",
      title: `Copy ${text}`,
      onClick: async () => {
        const ok = await copyText(text);
        toast(ok ? `Copied ${text}` : `Could not copy ${text}`, { kind: ok ? "success" : "error" });
      },
    });
  }
  el.classList.add("tok-id");
  const inner = el.querySelector(".chip-text");
  if (inner && inner.firstChild) mapNode(ctx, inner.firstChild, start, end, false);
  mapNode(ctx, el, start, end, true);
  return el;
}

/** The menu of a tag's chip when the tag names no vendor or topic yet: create a topic or a vendor of that name. */
function offerCreate(anchor, name) {
  menu(anchor, ["topic", "vendor"].map((kind) => ({
    label: `Create ${kind} ${name}`,
    icon: "plus",
    onSelect: () => createFromChip(anchor, name, kind),
  })), { label: `Create ${name}` });
}

/**
 * Create the vendor or topic a chip names, then put the focus (which the menu gave back to the chip) on the new
 * category's chip. A view that draws its lines again on "categories-changed" (the editor) has replaced the chip by
 * then, so the new one is found in the closest ancestor still on the page; a view that does not (a record page's
 * notes) gets the new chip in place of this one.
 */
async function createFromChip(anchor, name, kind) {
  const around = [];
  for (let n = anchor.parentElement; n; n = n.parentElement) around.push(n);
  try {
    await post("/api/categories", { name, kind }, { quiet: true });
  } catch (err) {
    if (!err || err.status !== 409) {                    // 409: the name is taken by now, and the refresh shows it
      toast((err && err.message) || `Could not create the ${kind}.`, { kind: "error" });
      return;
    }
  }
  try {
    await refreshCategories();
  } catch {
    return;                                              // the tag still resolves on the next refresh
  }
  const { category } = resolveCategoryToken(name);
  if (!category) return;
  if (anchor.isConnected) {
    const focused = document.activeElement === anchor;
    const next = catChip(category, { href: `#/category/${category.id}` });
    next.classList.add("tok", "tok-cat");
    anchor.replaceWith(next);
    if (focused) next.focus({ preventScroll: true });
    return;
  }
  if (document.activeElement && document.activeElement !== document.body) return;   // the focus went elsewhere
  const host = around.find((n) => n.isConnected);
  const next = host && host.querySelector(`.tok-cat[data-category-id="${category.id}"]`);
  if (next) next.focus({ preventScroll: true });
}

function tokenNode(t, body, ctx) {
  if (t.type === "category") {
    const { category, suffix } = resolveCategoryToken(t.value);
    const tokenEnd = t.end - suffix.length;
    let el;
    if (category) {
      el = catChip(category, ctx.links ? { href: `#/category/${category.id}` } : {});
    } else {
      // Where chips are links, an unknown tag is a button that offers to create it (dashed edge in app.css)
      const create = ctx.links && validName(t.value);
      el = catChip(t.value, create ? { onClick: (e) => offerCreate(e.currentTarget, t.value) } : {});
      if (create) el.setAttribute("aria-haspopup", "menu");
    }
    el.classList.add("tok", "tok-cat");
    mapNode(ctx, el, t.start, tokenEnd, true);
    if (!suffix) return el;
    const frag = document.createDocumentFragment();
    frag.append(el, textNode(ctx, body, tokenEnd, t.end));
    return frag;
  }
  if (t.type === "wait") {
    const person = resolvePerson(t.value);
    const name = person ? person.name : t.value;
    const el = waitChip(name, person && ctx.links ? { href: `#/person/${person.id}` } : {});
    el.classList.add("tok", "tok-wait");
    mapNode(ctx, el, t.start, t.end, true);
    return el;
  }
  // due: a normalized date, an expression the server normalizes on save, or text it cannot read
  const iso = dueIso(t.value) || parseDue(t.value, ctx.base);
  const el = iso
    ? dueChip(iso, { status: ctx.status, asOf: ctx.asOf })
    : chip(body.slice(t.start, t.end), { kind: "due", cls: "chip-invalid", title: BAD_DUE_TITLE });
  el.classList.add("tok", "tok-due");
  if (iso) el.dataset.due = iso;
  mapNode(ctx, el, t.start, t.end, true);
  return el;
}

function atomNode(it, body, ctx) {
  if (it.kind === "token") return tokenNode(it.token, body, ctx);
  if (it.kind === "code") {
    const el = h("code", { class: "tok-code" });
    el.append(textNode(ctx, body, it.start + 1, it.end - 1));
    mapNode(ctx, el, it.start, it.end, true);
    return el;
  }
  if (it.kind === "url") {
    const url = body.slice(it.start, it.end);
    const el = h("a", { class: "tok-link", href: url, target: "_blank", rel: "noopener noreferrer", title: url });
    el.append(textNode(ctx, body, it.start, it.end));
    return el;
  }
  return idChip(body.slice(it.start, it.end), it.start, it.end, ctx);
}

function buildInto(parent, items, from, to, body, ctx) {
  for (let i = from; i < to; i += 1) {
    const it = items[i];
    if (it.kind === "delim" && it.pair !== undefined && !it.closer && it.pair < to) {
      const el = document.createElement(it.ch === "*" ? "strong" : "em");
      buildInto(el, items, i + 1, it.pair, body, ctx);
      parent.append(el);
      i = it.pair;
    } else if (it.kind === "text" || it.kind === "delim") {
      parent.append(textNode(ctx, body, it.start, it.end));
    } else {
      parent.append(atomNode(it, body, ctx));
    }
  }
}

/**
 * Render a body as inline DOM with the structural prefix removed.
 * opts {status (task status for due colors; default from the body), asOf (reference day for due colors,
 *       default state.today), base (day for relative due expressions, default today),
 *       links (category, person, and ServiceNow chips as links; default true),
 *       offsets (a Map that receives node -> {start, end, atomic} raw-body offsets for caret mapping)}
 * Text is never parsed as HTML.
 */
export function renderInline(body, opts = {}) {
  const text = body == null ? "" : String(body);
  const parsed = parseBlock(text);
  const ctx = {
    status: opts.status !== undefined ? opts.status : parsed.status,
    asOf: opts.asOf || state.today || localTodayIso(),
    base: opts.base || state.today || localTodayIso(),
    links: opts.links !== false,
    offsets: opts.offsets || null,
  };
  const items = buildItems(text, parsed);
  pairDelims(items);
  const frag = document.createDocumentFragment();
  buildInto(frag, items, 0, items.length, text, ctx);
  return frag;
}
