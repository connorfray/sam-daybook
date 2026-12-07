// util.js: small helpers shared by every module. No imports, no DOM state.
//
// h(tag, attrs, ...children) builds elements without innerHTML. fmt mirrors the
// display formats in daybook/dates.py exactly ("Nov 3, 2026", "Mon, Nov 16",
// "3:42 PM", "FY27 Q2"). ISO dates are parsed as local calendar dates, never UTC.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]; // Python weekday(): Monday is 0
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const BOOL_PROPS = new Set(["checked", "selected", "indeterminate", "multiple", "muted"]);

// ---------------------------------------------------------------------------
// DOM
// ---------------------------------------------------------------------------

/**
 * Create an element.
 *   attrs.class      string, or array of strings (falsy entries dropped)
 *   attrs.text       textContent
 *   attrs.onClick    any on<Event> function becomes addEventListener("<event>")
 *   attrs.dataset    object copied into el.dataset
 *   attrs.style      object (camelCase or --custom-props) or a cssText string
 *   attrs["aria-*"]  set as given (true/false become "true"/"false")
 *   attrs.value      set as a property after children (so <select> keeps it)
 *   anything else    setAttribute; true means present, false/null/undefined are skipped
 * Children: nodes, strings, numbers, or nested arrays; null, undefined, and booleans are skipped.
 */
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  let value;
  let hasValue = false;
  if (attrs) {
    for (const [key, v] of Object.entries(attrs)) {
      if (key.startsWith("aria-")) {
        if (v != null) el.setAttribute(key, String(v));
        continue;
      }
      if (v == null || v === false) continue;
      if (key === "class" || key === "className") {
        const cls = Array.isArray(v) ? v.filter(Boolean).join(" ") : String(v);
        if (cls) el.className = cls;
      } else if (key === "text") {
        el.textContent = String(v);
      } else if (key === "dataset") {
        for (const [dk, dv] of Object.entries(v)) if (dv != null) el.dataset[dk] = String(dv);
      } else if (key === "style") {
        if (typeof v === "string") el.style.cssText = v;
        else for (const [prop, pv] of Object.entries(v)) {
          if (pv == null) continue;
          if (prop.includes("-")) el.style.setProperty(prop, String(pv));
          else el.style[prop] = pv;
        }
      } else if (key.startsWith("on") && typeof v === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), v);
      } else if (key === "value") {
        value = v;
        hasValue = true;
      } else if (BOOL_PROPS.has(key)) {
        el[key] = Boolean(v);
      } else if (key === "htmlFor") {
        el.setAttribute("for", String(v));
      } else {
        el.setAttribute(key, v === true ? "" : String(v));
      }
    }
  }
  appendChildren(el, children);
  if (hasValue) el.value = value;
  return el;
}

function appendChildren(el, children) {
  for (const child of children) {
    if (child == null || typeof child === "boolean") continue;
    if (Array.isArray(child)) appendChildren(el, child);
    else if (child instanceof Node) el.appendChild(child);
    else el.appendChild(document.createTextNode(String(child)));
  }
}

/** HTML-escape text (for the rare places that build markup strings). */
export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
}

/** Random UUID v4. */
export function uuid() {
  if (globalThis.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const hex = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Debounce: the returned function has .cancel(), .flush(), and .pending(). */
export function debounce(fn, ms) {
  let timer = null;
  let lastArgs = [];
  let lastThis = null;
  function debounced(...args) {
    lastArgs = args;
    lastThis = this;
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn.apply(lastThis, lastArgs);
    }, ms);
  }
  debounced.cancel = () => {
    clearTimeout(timer);
    timer = null;
  };
  debounced.flush = () => {
    if (timer === null) return undefined;
    clearTimeout(timer);
    timer = null;
    return fn.apply(lastThis, lastArgs);
  };
  debounced.pending = () => timer !== null;
  return debounced;
}

/** Case-insensitive key for names and aliases (text.name_key). */
export function nameKey(name) {
  return String(name ?? "").trim().split(/\s+/).join(" ").toLowerCase();
}

/** "1 task", "3 tasks"; pass the plural when it is not word + "s". */
export function plural(n, word, pluralWord) {
  return `${n} ${n === 1 ? word : pluralWord || word + "s"}`;
}

export function clamp(n, lo, hi) {
  return Math.min(Math.max(n, lo), hi);
}

// ---------------------------------------------------------------------------
// Dates (local calendar dates; same rules as daybook/dates.py)
// ---------------------------------------------------------------------------

/** "2026-11-03" (or a longer ISO timestamp, or a Date) -> local Date at midnight, else null. */
export function parseIso(value) {
  if (value == null || value === "") return null;
  if (value instanceof Date) {
    if (Number.isNaN(value.getTime())) return null;
    return makeDate(value.getFullYear(), value.getMonth() + 1, value.getDate());
  }
  const m = /^\s*(\d{4})-(\d{1,2})-(\d{1,2})/.exec(String(value));
  if (!m) return null;
  return makeDate(Number(m[1]), Number(m[2]), Number(m[3]));
}

function makeDate(y, mo, d, hh = 0, mi = 0, ss = 0, ms = 0) {
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  const dt = new Date(2000, 0, 1, hh, mi, ss, ms);
  dt.setFullYear(y, mo - 1, d);
  if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d) return null;
  return dt;
}

/** ISO date-time (local, naive; any offset is ignored like dates.parse_iso_datetime) -> Date. */
export function parseDateTime(value) {
  if (value == null || value === "") return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  const s = String(value).trim();
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2})(?::(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?$/.exec(s);
  if (m) {
    const ms = m[7] ? Math.floor(Number(m[7].padEnd(6, "0")) / 1000) : 0;
    return makeDate(Number(m[1]), Number(m[2]), Number(m[3]),
      Number(m[4] || 0), Number(m[5] || 0), Number(m[6] || 0), ms);
  }
  return parseIso(s);
}

/** Date -> "YYYY-MM-DD" (local). */
export function toIso(d) {
  if (!(d instanceof Date) || Number.isNaN(d.getTime())) return null;
  return `${String(d.getFullYear()).padStart(4, "0")}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Local now as a naive ISO timestamp with microseconds, like dates.now_iso(). */
export function nowIso() {
  const d = new Date();
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${toIso(d)}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}000`;
}

export function localTodayIso() {
  return toIso(new Date());
}

/** ISO date plus n days -> ISO date (null for a bad date). */
export function addDays(iso, n) {
  const d = parseIso(iso);
  if (!d) return null;
  d.setDate(d.getDate() + Number(n || 0));
  return toIso(d);
}

/** Whole days from a to b (positive when b is later), like dates.days_between. */
export function daysBetween(aIso, bIso) {
  const a = parseIso(aIso);
  const b = parseIso(bIso);
  if (!a || !b) return NaN;
  const ua = Date.UTC(a.getFullYear(), a.getMonth(), a.getDate());
  const ub = Date.UTC(b.getFullYear(), b.getMonth(), b.getDate());
  return Math.round((ub - ua) / 86400000);
}

/** Monday of the week containing iso. */
export function weekStart(iso) {
  const d = parseIso(iso);
  if (!d) return null;
  d.setDate(d.getDate() - pyWeekday(d));
  return toIso(d);
}

function pyWeekday(d) {
  return (d.getDay() + 6) % 7;
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

/** Display formats; outputs equal daybook/dates.py. Empty string for missing or bad input. */
export const fmt = {
  /** "Nov 3, 2026" */
  date(value) {
    const d = parseIso(value);
    return d ? `${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}` : "";
  },
  /** "Nov 20" */
  monthDay(value) {
    const d = parseIso(value);
    return d ? `${MONTHS[d.getMonth()]} ${d.getDate()}` : "";
  },
  /** "Mon, Nov 16" (due chips) */
  dateShort(value) {
    const d = parseIso(value);
    return d ? `${WEEKDAYS[pyWeekday(d)]}, ${MONTHS[d.getMonth()]} ${d.getDate()}` : "";
  },
  /** "Tue, Nov 3, 2026" (day header) */
  weekdayDate(value) {
    const d = parseIso(value);
    return d ? `${WEEKDAYS[pyWeekday(d)]}, ${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}` : "";
  },
  /** "3:42 PM" */
  time(value) {
    const dt = parseDateTime(value);
    if (!dt) return "";
    const hour = dt.getHours() % 12 || 12;
    return `${hour}:${pad2(dt.getMinutes())} ${dt.getHours() < 12 ? "AM" : "PM"}`;
  },
  /** "Nov 3, 2026, 3:42 PM" */
  dateTime(value) {
    const dt = parseDateTime(value);
    return dt ? `${fmt.date(dt)}, ${fmt.time(dt)}` : "";
  },
  /**
   * "FY27 Q2" for Nov 3, 2026 with a fiscal year that starts in July (startMonth 7), "FY26 Q4" with one that starts
   * in January. A fiscal year is named for the calendar year it ends in; its quarters count from startMonth (setting
   * fiscal_year_start_month), and anything but a whole number from 1 to 12 counts as January (dates.fy_start_month).
   */
  fyQuarter(value, startMonth = 1) {
    const d = parseIso(value);
    if (!d) return "";
    const start = Number.isInteger(startMonth) && startMonth >= 1 && startMonth <= 12 ? startMonth : 1;
    const month = d.getMonth() + 1;
    const fy = start > 1 && month >= start ? d.getFullYear() + 1 : d.getFullYear();
    const quarter = Math.floor((((month - start) % 12) + 12) % 12 / 3) + 1;
    return `FY${pad2(fy % 100)} Q${quarter}`;
  },
};

// ---------------------------------------------------------------------------
// Clipboard
// ---------------------------------------------------------------------------

/** Copy text; resolves true on success. Falls back to execCommand when the API is refused. */
export async function copyText(text) {
  const value = String(text ?? "");
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // fall through to the legacy path
  }
  const active = document.activeElement;
  const ta = document.createElement("textarea");
  ta.value = value;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "0";
  ta.style.left = "0";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  let ok = false;
  try {
    ta.select();
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  ta.remove();
  if (active && typeof active.focus === "function") active.focus({ preventScroll: true });
  return ok;
}
