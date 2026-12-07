// editor.js: the day outliner (SPEC 6, CONTRACTS 13 "Editor").
//
// createEditor(rootEl, {day, blocks, readOnly}) renders a day's blocks as an outline. The focused
// block is one plain textarea showing the raw text with tokens; every other block is rendered with
// chips (tokens.js). Changes are saved as block operations (POST /api/days/<day>/ops) after 800 ms
// of idle, at once on blur and flush(), one request at a time; later changes queue and merge.
// Nothing typed is ever dropped: failed saves keep the text and retry, conflicts keep a copy,
// pagehide sends whatever is left with fetch keepalive, and the save queue is kept in a crash journal
// (journal.js) that another window replays if this one dies before the server confirms it.
//
// Retries: 2 s, 5 s, 10 s, 30 s, then every minute; while the server does not answer, every 5 s at most, and at
// once when it answers again ("connection-restored", api.js). A refusal (status 400 to 499) is the server's answer
// to the text: after the same one 3 times in a row the automatic tries stop (Try again and any new change still
// save). A failed save shows a banner; a closed editor's banner names its day and has Show, and Copy the text, which
// puts its unsaved lines on the clipboard (no screen shows them once the editor is closed).
// Every editor emits "save-state" {date, state: "saved" | "saving" | "failed", at} for its day (daySaveState):
// the day header shows it.

import { h, uuid, plural, fmt, nowIso, copyText } from "./util.js";
import { icon, banner, clearBanner, toast } from "./ui.js";
import { state, on, emit } from "./state.js";
import { post, postKeepalive, clientId } from "./api.js";
import { navigate } from "./router.js";
import { parseBlock, renderInline, setTaskStatus as statusBody, TASK_RE, HEADING_RE } from "./tokens.js";
import { attachTokenAutocomplete, caretOffset, caretRect } from "./autocomplete.js";
import { PAGE_ID, saveJournal, conflictNote } from "./journal.js";

const SAVE_IDLE_MS = 800;
const TYPING_MS = 5000;
const RETRY_MS = [2000, 5000, 10000, 30000, 60000];
const OFFLINE_RETRY_MS = 5000;   // while the server does not answer, the longest wait between tries
const REFUSALS = 3;              // the same refusal (400 to 499) this many times in a row ends the automatic tries
// Edge lets keepalive requests carry 64 KiB of body (UTF-8 bytes, all in flight together); stay under it.
const KEEPALIVE_LIMIT = 60000;
// Batches bigger than this save at once instead of after 800 ms of idle, so little is left for pagehide.
const LARGE_BATCH = 30000;
export const PLACEHOLDER = "Type a note. [ ] makes a task, @ tags a vendor or topic, due:fri sets a date, wait: names who you wait on.";
const CONFLICT_BANNER = "editor-conflict";
const SAVE_BANNER = "editor-save";
// A private line's lock: where the line goes. The switch in Settings, Paths can leave private lines out
// of the folder Claude reads.
const PRIVATE_TITLE = "Private: kept out of vendor notes files. Still in the folder Claude reads (unless you turn that "
  + "off in Settings) and in backups.";
let editorSeq = 0;
// Each editor saves as its own client (window id, page load PAGE_ID, editor number). The server never treats
// a save from the same client as stale, so a closed editor still retrying an old save (or a keepalive sent
// before a reload) gets a conflicting copy instead of overwriting newer text typed in this window. A crash
// journal replayed by another window uses the same client id, so ops the server already has change nothing.
const AUTO_HEIGHT = !(globalThis.CSS && CSS.supports && CSS.supports("field-sizing", "content"));

// Bullet markers stripped from pasted lines: - * + and the common Word and Outlook bullets (the Symbol and
// Wingdings private-use bullets too). Outlook puts non-breaking spaces after the marker, Word a tab. A line
// that is only a marker (a template line like "- ") becomes an empty block. The section sign is Word's
// third-level bullet only when a tab or a non-breaking space follows it, so a section reference keeps it.
const BULLET_CHARS = String.fromCharCode(0x2022, 0x25E6, 0x25AA, 0x2023, 0x2219, 0x00B7, 0x25CF, 0x25CB,
  0x25A0, 0x25A1, 0x2013, 0x2014, 0x2043, 0xF0B7, 0xF0A7);
const BULLET_RE = new RegExp(
  `^(?:(?:[-*+${BULLET_CHARS}]|o(?=[ \\t\\xa0])|\\d{1,3}[.)])(?:[ \\t\\xa0]+|$)|\\xa7[\\t\\xa0][ \\t\\xa0]*)`);
// Pasted text that is a task already: "[ ] Call the rep", or a Markdown list item ("- [ ] ", "* [ ] ", "+ [ ] "),
// maybe indented ("  - [ ] "); onPaste keeps its "[ ] " and drops what is before it
const PASTED_TASK_RE = /^[ \t]*(?:[-*+] )?\[ \] /;
// The line Enter starts after a task (and Ctrl+Enter makes of an empty line): the task marker alone
const NEW_TASK = "[ ] ";

/**
 * Split pasted or template text into outline items: [{depth, text}].
 * Indentation comes from leading tabs (4 columns) and spaces; bullet markers are stripped; blank lines
 * are skipped. Lines after a "#", "##", or "###" heading belong to it (until a heading of the same or a
 * higher level), the way notes typed under a heading do. A line is never more than one level deeper
 * than the line before it.
 */
export function splitOutline(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  const items = [];
  const indents = []; // columns of the open (less indented) lines
  const heads = [];   // open headings: {raw, level}
  for (const raw of lines) {
    const line = raw.replace(/[ \t\xa0]+$/, "");
    if (!line.trim()) continue;
    const lead = /^[ \t\xa0]*/.exec(line)[0];
    let cols = 0;
    for (const ch of lead) cols = ch === "\t" ? cols + 4 - (cols % 4) : cols + 1;
    let rest = line.slice(lead.length);
    const bullet = BULLET_RE.exec(rest);
    if (bullet) rest = rest.slice(bullet[0].length);
    while (indents.length && indents[indents.length - 1] >= cols) indents.pop();
    const rawDepth = indents.length;
    indents.push(cols);
    while (heads.length && heads[heads.length - 1].raw > rawDepth) heads.pop();
    const heading = /^(#{1,3})[ \t]/.exec(rest);
    if (heading) {
      const level = heading[1].length;
      while (heads.length && heads[heads.length - 1].raw >= rawDepth && heads[heads.length - 1].level >= level) heads.pop();
    }
    const prev = items.length ? items[items.length - 1].depth : -1;
    items.push({ depth: Math.min(rawDepth + heads.length, prev + 1), text: rest });
    if (heading) heads.push({ raw: rawDepth, level: heading[1].length });
  }
  return items;
}

function isMid(a, m, b) {
  return a < m && m < b && Number.isFinite(m);
}

/** Text of a plain bullet: not empty, not a heading, not a task (an update block is no plain bullet either). */
function plainBody(body) {
  const s = String(body ?? "");
  return Boolean(s.trim()) && !TASK_RE.test(s) && !HEADING_RE.test(s);
}

const isHigh = (c) => c >= 0xd800 && c <= 0xdbff;
const isLow = (c) => c >= 0xdc00 && c <= 0xdfff;

/**
 * A caret offset moved off the middle of a surrogate pair (an emoji is two UTF-16 units), so no split,
 * paste, or insert can cut a character in two. Offsets on a character boundary come back unchanged.
 */
export function snapCaret(value, i) {
  const s = String(value ?? "");
  const n = Number(i) || 0;
  if (n > 0 && n < s.length && isHigh(s.charCodeAt(n - 1)) && isLow(s.charCodeAt(n))) return n + 1;
  return n;
}

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;

/** The server answered and refused the request itself (bad input), as opposed to failing or being away. */
function refused(err) {
  return Boolean(err) && (err.status === 400 || err.status === 422);
}

/** Text the server can store: any lone half of a surrogate pair becomes U+FFFD. */
function wellFormed(text) {
  const s = String(text ?? "");
  return typeof s.toWellFormed === "function" ? s.toWellFormed() : s.replace(LONE_SURROGATE, "\uFFFD");
}

/** Size of a string in UTF-8 bytes (what a request body weighs; keepalive limits count bytes). */
function utf8Length(s) {
  let n = 0;
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    if (c < 0x80) n += 1;
    else if (c < 0x800) n += 2;
    else if (isHigh(c) && isLow(s.charCodeAt(i + 1))) {
      n += 4;
      i += 1;
    } else n += 3;
  }
  return n;
}

// Every editor that may still hold unsaved text: the one on screen and closed ones still saving.
const live = new Set();

/**
 * True when closing or reloading the window now could lose text: an editor has unsaved changes and its
 * last save failed (the server is away or refused it), or the changes are too big for the pagehide
 * keepalive request.
 */
export function unsavedAnywhere() {
  for (const ed of live) if (ed.atRisk()) return true;
  return false;
}

/** Save every editor now (and also, an editor-like object not created here). True when nothing is left unsaved. */
export async function flushAll(also = null) {
  const list = Array.from(live);
  const results = await Promise.all(list.map((ed) => ed.flush().catch(() => false)));
  let ok = results.every(Boolean);
  if (also && !live.has(also) && typeof also.flush === "function") {
    try {
      ok = (await also.flush()) !== false && ok;
    } catch {
      ok = false;
    }
  }
  return ok;
}

// The browser asks before closing or reloading while text could be lost (SPEC 6: nothing is ever lost).
window.addEventListener("beforeunload", (e) => {
  if (!unsavedAnywhere()) return;
  e.preventDefault();
  e.returnValue = "unsaved";   // older engines ask only for a non-empty value; the browser shows its own text
});

// Back from the back-forward cache: another window may have replayed and dropped the journals meanwhile.
window.addEventListener("pageshow", (e) => {
  if (e.persisted) for (const ed of live) ed.journalSoon();
});

// The server answers again: every editor whose save could not reach it (closed ones still saving too) tries at once.
on("connection-restored", () => {
  for (const ed of live) if (ed.offline && ed.hasPending()) ed.requestSave();
});

const STATE_RANK = { saved: 0, saving: 1, failed: 2 };

/**
 * How the saving of a day's notes stands in this window, over its editors (the one on screen and closed ones still
 * saving): "failed" while one's last save failed, else "saving" while one has changes on their way, else "saved".
 * {date, state, at}: at is when that state began (for "saved", the newest save). null before any change here.
 */
export function daySaveState(day) {
  let best = null;
  for (const ed of live) {
    if (ed.day !== day || !ed.saveState) continue;
    const rank = STATE_RANK[ed.saveState];
    const bestRank = best ? STATE_RANK[best.saveState] : -1;
    if (rank > bestRank || (rank === bestRank && ed.stateAt > best.stateAt)) best = ed;
  }
  return best ? { date: day, state: best.saveState, at: best.stateAt } : null;
}

class Editor {
  constructor(root, { day, blocks = [], readOnly = false } = {}) {
    this.root = root;
    this.day = day;
    this.readOnly = Boolean(readOnly);
    this.blocks = new Map();      // id -> record
    this.els = new Map();         // id -> {block, row, toggle, lock, marker, meta, main, text, children, offsets}
    this.deletes = new Map();     // id -> base updated_at (delete ops waiting to be sent)
    this.kids = new Map();        // parent id (null for top) -> [record] in position order
    this.indexStale = true;
    this.editingId = null;
    this.rovingId = null;
    this.openedOn = null;         // the row focusLast() focused, until it loses focus
    this.lastKeyAt = 0;
    this.goalX = null;
    this.relayoutDepth = 0;
    this.saveTimer = null;
    this.retryTimer = null;
    this.failures = 0;
    this.lastError = null;        // the ApiError of the last failed save (its banner)
    this.refusals = 0;            // refusals in a row with the same status (refusalStatus); REFUSALS ends the retries
    this.refusalStatus = 0;
    this.saveState = null;        // "saving" | "saved" | "failed" once something changed here (daySaveState)
    this.stateAt = null;          // when saveState began (nowIso)
    this.wantSave = false;
    this.running = null;
    this.offline = false;         // the last save failed because the server could not be reached
    this.destroyed = false;
    this.pendingClick = null;
    this.journalQueued = false;
    this.undo = null;             // {changes, toast}: the "Made a task with N subtasks." toast while its Undo applies
    this.lastMake = null;         // {id, at}: the last marker click that made a task (see secondClick)
    this.markersLater = false;    // true while makeTasks or undoTasks change many blocks (see refreshMarkers)
    this.unsubs = [];

    root.classList.add("editor");
    if (this.readOnly) root.classList.add("is-readonly");
    root.setAttribute("role", "group");
    root.setAttribute("aria-label", day ? `Notes for ${fmt.weekdayDate(day)}` : "Notes");
    this.list = h("div", { class: "ed-root", role: "presentation" });
    const seq = (editorSeq += 1);
    this.seq = seq;
    this.clientId = `${clientId}:${PAGE_ID}:${seq}`;
    this.hintEdit = h("p", { class: "sr-only", id: `ed-hint-edit-${seq}`,
      text: "Enter adds a line. Tab and Shift+Tab indent. Ctrl+Enter makes a task, and the bullets under it subtasks. "
        + "Escape leaves the line." });
    this.hintRow = h("p", { class: "sr-only", id: `ed-hint-row-${seq}`,
      text: "Enter edits this line. Up and Down move between lines. Ctrl+Enter makes a task, and the bullets under it subtasks." });
    root.replaceChildren(this.list, this.hintEdit, this.hintRow);

    this.input = h("textarea", {
      class: "ed-input",
      rows: "1",
      spellcheck: "true",
      autocomplete: "off",
      "aria-label": "Line text",
      "aria-multiline": "true",
      "aria-describedby": this.hintEdit.id,
    });
    if (!this.readOnly) {
      // The autocomplete listens first so it can take Enter, Tab, arrows, and Escape while open.
      this.ac = attachTokenAutocomplete(this.input, { allowCreate: true });
      this.input.addEventListener("keydown", (e) => this.onKeyDown(e));
      this.input.addEventListener("input", () => this.onInput());
      this.input.addEventListener("paste", (e) => this.onPaste(e));
      this.input.addEventListener("blur", () => this.onBlur());
    }

    this.onMouseDown = (e) => this.handleMouseDown(e);
    this.onMouseUp = (e) => this.handleMouseUp(e);
    this.onVisibility = () => {
      if (document.visibilityState === "hidden") this.requestSave();
    };
    root.addEventListener("mousedown", this.onMouseDown);
    document.addEventListener("mouseup", this.onMouseUp, true);
    document.addEventListener("visibilitychange", this.onVisibility);
    const rerender = () => this.rerenderAll();
    this.unsubs.push(on("categories-changed", rerender), on("people-changed", rerender), on("today-changed", rerender));
    this.unsubs.push(on("settings-changed", ({ key } = {}) => {
      if (!key || key === "servicenow_base_url") rerender();
    }));

    for (const b of blocks || []) {
      if (b && !b.deleted_at && (!b.day || b.day === day)) this.addRecord(this.fromServer(b));
    }
    if (!this.blocks.size && !this.readOnly) this.seedEmptyDay();
    this.relayout();
    if (!this.readOnly) live.add(this);
  }

  // -------------------------------------------------------------------------
  // Model
  // -------------------------------------------------------------------------

  fromServer(b) {
    return {
      id: b.id,
      parent_id: b.parent_id || null,
      position: Number(b.position) || 0,
      body: b.body || "",
      private: Boolean(b.private),
      collapsed: Boolean(b.collapsed),
      task_ref: b.task_ref || null,
      conflict_of: b.conflict_of || null,
      base: b.updated_at || null,
      server: b,
      serverBody: null,       // the server's body for the block being edited, shown when it is left
      serverCopy: null,       // with serverBody: a server copy (and base) taken then too, if still unchanged
      rev: 0,
      dirty: false,
      isNew: false,
      pending: false,
    };
  }

  newRecord(fields) {
    return {
      id: uuid(),
      parent_id: null,
      position: 1,
      body: "",
      private: false,
      collapsed: false,
      task_ref: null,
      conflict_of: null,
      base: null,
      server: null,
      serverBody: null,
      serverCopy: null,
      rev: 0,
      dirty: false,
      isNew: true,
      pending: false,
      ...fields,
    };
  }

  addRecord(rec) {
    this.blocks.set(rec.id, rec);
    this.indexStale = true;
    return rec;
  }

  /** An empty day shows the template (today only) or one empty block; neither is saved until the first edit. */
  seedEmptyDay() {
    const template = this.day === state.today ? String(state.settings.day_template || "") : "";
    const items = template.trim() ? splitOutline(template) : [];
    if (!items.length) {
      this.addRecord(this.newRecord({ pending: true }));
      return;
    }
    const last = [];
    const count = new Map();
    for (const item of items) {
      const parent = item.depth > 0 ? last[item.depth - 1] : null;
      const key = parent ? parent.id : null;
      const n = (count.get(key) || 0) + 1;
      count.set(key, n);
      const rec = this.addRecord(this.newRecord({ pending: true, parent_id: key, position: n, body: item.text }));
      last[item.depth] = rec;
      last.length = item.depth + 1;
    }
  }

  reindex() {
    if (!this.indexStale) return;
    this.kids = new Map();
    for (const rec of this.blocks.values()) {
      const parent = rec.parent_id && this.blocks.has(rec.parent_id) && rec.parent_id !== rec.id ? rec.parent_id : null;
      if (!this.kids.has(parent)) this.kids.set(parent, []);
      this.kids.get(parent).push(rec);
    }
    for (const list of this.kids.values()) {
      list.sort((a, b) => a.position - b.position || String(a.id).localeCompare(String(b.id)));
    }
    this.indexStale = false;
  }

  childrenOf(id) {
    this.reindex();
    return this.kids.get(id ?? null) || [];
  }

  parentOf(rec) {
    return rec.parent_id && rec.parent_id !== rec.id ? this.blocks.get(rec.parent_id) || null : null;
  }

  siblingsOf(rec) {
    const parent = this.parentOf(rec);
    return this.childrenOf(parent ? parent.id : null);
  }

  hasKids(id) {
    return this.childrenOf(id).length > 0;
  }

  /** A plain bullet: a non-empty block that is not a heading, a task, or an update block (task_ref). */
  isPlain(rec) {
    return Boolean(rec) && !rec.task_ref && plainBody(rec.body);
  }

  /** The plain bullets under rec at any depth, folded ones included, in document order (its subtasks to be). */
  plainBelow(rec) {
    const out = [];
    const seen = new Set([rec.id]);
    const walk = (id) => {
      for (const kid of this.childrenOf(id)) {
        if (seen.has(kid.id)) continue;
        seen.add(kid.id);
        if (this.isPlain(kid)) out.push(kid);
        walk(kid.id);
      }
    };
    walk(rec.id);
    return out;
  }

  /** Every record in document order (parents before children); visibleOnly skips collapsed subtrees. */
  order(visibleOnly = false) {
    const out = [];
    const seen = new Set();
    const walk = (parentId) => {
      for (const rec of this.childrenOf(parentId)) {
        if (seen.has(rec.id)) continue;
        seen.add(rec.id);
        out.push(rec);
        if (!visibleOnly || !rec.collapsed) walk(rec.id);
      }
    };
    walk(null);
    return out;
  }

  prevVisible(id) {
    const list = this.order(true);
    const i = list.findIndex((r) => r.id === id);
    return i > 0 ? list[i - 1] : null;
  }

  nextVisible(id) {
    const list = this.order(true);
    const i = list.findIndex((r) => r.id === id);
    return i >= 0 && i < list.length - 1 ? list[i + 1] : null;
  }

  ancestors(rec) {
    const out = [];
    const seen = new Set([rec.id]);
    let cur = this.parentOf(rec);
    while (cur && !seen.has(cur.id)) {
      out.push(cur);
      seen.add(cur.id);
      cur = this.parentOf(cur);
    }
    return out;
  }

  effPrivate(rec) {
    if (rec.private) return true;
    if (this.ancestors(rec).some((a) => a.private)) return true;
    return Boolean(rec.task_ref && rec.server && rec.server.eff_private);
  }

  /** Give the siblings of parentId evenly spaced positions (when midpoints run out of precision). */
  renumber(parentId) {
    this.childrenOf(parentId).forEach((rec, i) => {
      if (rec.position !== i + 1) {
        rec.position = i + 1;
        this.touch(rec);
      }
    });
    this.indexStale = true;
  }

  /** Position for a new sibling right after rec. */
  posAfter(rec) {
    let sibs = this.siblingsOf(rec);
    let i = sibs.indexOf(rec);
    if (i < sibs.length - 1) {
      let mid = (rec.position + sibs[i + 1].position) / 2;
      if (!isMid(rec.position, mid, sibs[i + 1].position)) {
        this.renumber(rec.parent_id);
        sibs = this.siblingsOf(rec);
        i = sibs.indexOf(rec);
        mid = (rec.position + sibs[i + 1].position) / 2;
      }
      return mid;
    }
    return rec.position + 1;
  }

  /** Position for a new sibling right before rec. */
  posBefore(rec) {
    let sibs = this.siblingsOf(rec);
    let i = sibs.indexOf(rec);
    if (i > 0) {
      let mid = (sibs[i - 1].position + rec.position) / 2;
      if (!isMid(sibs[i - 1].position, mid, rec.position)) {
        this.renumber(rec.parent_id);
        sibs = this.siblingsOf(rec);
        i = sibs.indexOf(rec);
        mid = (sibs[i - 1].position + rec.position) / 2;
      }
      return mid;
    }
    return rec.position - 1;
  }

  firstChildPos(id) {
    const kids = this.childrenOf(id);
    return kids.length ? kids[0].position - 1 : 1;
  }

  lastChildPos(id) {
    const kids = this.childrenOf(id);
    return kids.length ? kids[kids.length - 1].position + 1 : 1;
  }

  // -------------------------------------------------------------------------
  // DOM
  // -------------------------------------------------------------------------

  blockEl(id) {
    let el = this.els.get(id);
    if (el) return el;
    const toggle = h("button", { type: "button", class: "ed-toggle", tabindex: "-1", "aria-label": "Collapse" },
      icon("chevron-down", { size: 14 }));
    const lock = h("button", { type: "button", class: "ed-lock", tabindex: "-1", "aria-label": "Make private",
      "aria-pressed": "false" }, icon("lock", { size: 13 }));
    const marker = h("div", { class: "ed-marker" });
    const meta = h("div", { class: "ed-meta" });
    const text = h("div", { class: "ed-text", tabindex: "-1", "aria-describedby": this.readOnly ? null : this.hintRow.id });
    const main = h("div", { class: "ed-main" }, meta, text);
    const row = h("div", { class: "ed-row" }, h("div", { class: "ed-gutter" }, lock, toggle), marker, main);
    const children = h("div", { class: "ed-children", role: "group" });
    const block = h("div", { class: "ed-block", dataset: { id } }, row, children);
    el = { block, row, toggle, lock, marker, meta, main, text, children, offsets: new Map(), rendered: null, state: "" };
    if (!this.readOnly) {
      toggle.addEventListener("click", () => this.toggleCollapse(id));
      lock.addEventListener("click", () => this.togglePrivate(id));
      text.addEventListener("keydown", (e) => this.onRowKeyDown(e, id));
    }
    this.els.set(id, el);
    return el;
  }

  /**
   * Make the DOM match the model (order, nesting, row state), keeping the caret where it was. Every change to the
   * outline (indent, outdent, move, paste, delete, server updates) ends here, so data-depth (the depth modulo 3:
   * dot, ring, small square in editor.css) is set again for every block each time.
   */
  relayout() {
    if (this.destroyed) return;
    this.withFocusKept(() => {
      this.reindex();
      const live = new Set();
      const place = (container, parentId, parentEff, depth) => {
        const list = this.childrenOf(parentId).filter((rec) => !live.has(rec.id));
        const marker = String(depth % 3);
        list.forEach((rec, i) => {
          live.add(rec.id);
          const el = this.blockEl(rec.id);
          const at = container.children[i] || null;
          if (at !== el.block) container.insertBefore(el.block, at);
          if (el.block.dataset.depth !== marker) el.block.dataset.depth = marker;
          const eff = parentEff || rec.private || Boolean(rec.task_ref && rec.server && rec.server.eff_private);
          this.refreshRow(rec, eff);
          place(el.children, rec.id, eff, depth + 1);
        });
        // Anything after the expected blocks is stale here; a block that moved is put back where it belongs.
        while (container.children.length > list.length) container.lastElementChild.remove();
      };
      place(this.list, null, false, 0);
      for (const [id, el] of this.els) {
        if (!live.has(id)) {
          el.block.remove();
          this.els.delete(id);
        }
      }
      if (this.rovingId && !this.blocks.has(this.rovingId)) this.rovingId = null;
      this.syncRoving();
    });
  }

  withFocusKept(fn) {
    const input = this.input;
    const had = document.activeElement === input;
    const start = input.selectionStart;
    const end = input.selectionEnd;
    const dir = input.selectionDirection;
    this.relayoutDepth += 1;
    try {
      fn();
    } finally {
      if (had && input.isConnected && document.activeElement !== input) {
        input.focus({ preventScroll: true });
        input.setSelectionRange(start, end, dir);
      }
      this.relayoutDepth -= 1;
    }
  }

  /** Row classes, gutter, marker, meta pills, and the rendered text when it changed. eff: effective private. */
  refreshRow(rec, effective) {
    const el = this.blockEl(rec.id);
    const parsed = parseBlock(rec.body);
    const kids = this.childrenOf(rec.id).length;
    const eff = effective === undefined ? this.effPrivate(rec) : effective;
    const editing = this.editingId === rec.id;
    const classes = [
      "ed-block",
      `kind-${parsed.kind}`,
      parsed.level ? `level-${parsed.level}` : "",
      parsed.status ? `status-${parsed.status}` : "",
      kids ? "has-children" : "",
      kids && rec.collapsed ? "is-collapsed" : "",
      rec.private ? "is-private" : "",
      eff && !rec.private ? "is-eff-private" : "",
      rec.task_ref ? "is-update" : "",
      rec.conflict_of ? "is-conflict" : "",
      editing ? "is-editing" : "",
    ].filter(Boolean).join(" ");
    if (el.block.className !== classes) el.block.className = classes;
    el.children.hidden = Boolean(kids && rec.collapsed);
    el.toggle.hidden = !kids;
    el.toggle.setAttribute("aria-label", rec.collapsed ? "Expand" : "Collapse");
    el.toggle.setAttribute("aria-expanded", rec.collapsed ? "false" : "true");
    el.lock.setAttribute("aria-label", rec.private ? "Make not private (Ctrl+Shift+P)" : "Make private (Ctrl+Shift+P)");
    el.lock.setAttribute("aria-pressed", rec.private ? "true" : "false");
    el.lock.title = rec.private ? PRIVATE_TITLE : eff ? "Private through its parent" : "Make private";
    this.renderMarker(rec, el, parsed);
    this.renderMeta(rec, el);
    if (!editing && el.rendered !== rec.body) this.renderText(rec, el, parsed);
  }

  /**
   * The marker: a task's check box; for a plain bullet (editable editors) a button that makes it a task, the plain
   * bullets under it subtasks (shown as an empty check box while the pointer is on the row; Ctrl+Enter on the row
   * is the keyboard way, so the button is out of the Tab order); otherwise the bullet dot.
   */
  renderMarker(rec, el, parsed) {
    const id = rec.id;
    const plain = parsed.kind !== "task" && !this.readOnly && this.isPlain(rec);
    const subtasks = plain ? this.plainBelow(rec).length : 0;
    const key = parsed.kind === "task" ? `task-${parsed.status}` : plain ? `make-${subtasks}` : "bullet";
    if (el.state === key) return;
    el.state = key;
    if (parsed.kind !== "task") {
      const dot = h("span", { class: "ed-bullet", "aria-hidden": "true" });
      if (!plain) {
        el.marker.replaceChildren(dot);
        return;
      }
      const label = subtasks ? `Make task with ${plural(subtasks, "subtask")} (Ctrl+Enter)` : "Make task (Ctrl+Enter)";
      const make = h("button", {
        type: "button",
        class: "ed-make",
        tabindex: "-1",
        title: label,
        "aria-label": label,
        "aria-keyshortcuts": "Control+Enter",
      }, dot, h("span", { class: "ed-make-box", "aria-hidden": "true" }));
      make.addEventListener("mousedown", (e) => e.preventDefault());   // focus and caret stay where they are
      make.addEventListener("click", (e) => this.makeTaskAt(id, e));
      el.marker.replaceChildren(make);
      return;
    }
    const done = parsed.status === "done";
    const dropped = parsed.status === "dropped";
    const box = h("button", {
      type: "button",
      class: ["ed-check", done && "checked", dropped && "dropped"],
      role: "checkbox",
      tabindex: "-1",
      "aria-checked": done ? "true" : dropped ? "mixed" : "false",
      "aria-label": done ? "Done. Mark open" : dropped ? "Dropped. Mark open" : "Mark done",
      disabled: this.readOnly,
    }, done ? icon("check", { size: 12 }) : dropped ? icon("minus", { size: 12 }) : null);
    if (!this.readOnly) {
      box.addEventListener("click", (e) => {
        if (!this.secondClick(id, e)) this.toggleDone(id);
      });
    }
    el.marker.replaceChildren(box);
  }

  /**
   * Markers of rec and every block above it (a plain bullet's marker counts the plain bullets under it). While
   * makeTasks or undoTasks change many blocks (markersLater), they wait for the one relayout that follows: counting
   * again above every changed block would take seconds in a deep outline.
   */
  refreshMarkers(rec) {
    if (this.markersLater) return;
    for (const r of [rec, ...this.ancestors(rec)]) {
      const el = this.els.get(r.id);
      if (el) this.renderMarker(r, el, parseBlock(r.body));
    }
  }

  renderMeta(rec, el) {
    const ref = rec.task_ref ? (rec.server && rec.server.ref_task) || { id: rec.task_ref, text: "", status: "open" } : null;
    const key = `${ref ? `${ref.id}|${ref.text}|${ref.status}` : ""}#${rec.conflict_of || ""}`;
    if (el.metaKey === key) return;
    el.metaKey = key;
    const parts = [];
    if (ref) {
      parts.push(h("a", {
        class: ["ed-ref", ref.status && ref.status !== "open" && "is-closed"],
        href: `#/task/${encodeURIComponent(ref.id)}`,
        title: "Open the task",
      }, icon("corner-down-right", { size: 12 }), h("span", { class: "ed-ref-text", text: `re: ${ref.text || "task"}` })));
    }
    if (rec.conflict_of) {
      parts.push(h("span", { class: "ed-conflict" },
        icon("triangle-alert", { size: 12 }),
        h("span", { text: "Conflicting copy" }),
        this.readOnly ? null : h("button", {
          type: "button",
          class: "ed-conflict-dismiss",
          text: "Keep both",
          "aria-label": "Keep both versions and remove this label",
          onClick: () => this.dismissConflict(rec.id),
        })));
    }
    el.meta.replaceChildren(...parts);
    el.meta.hidden = !parts.length;
  }

  renderText(rec, el, parsed) {
    el.offsets = new Map();
    el.text.replaceChildren(renderInline(rec.body, { offsets: el.offsets, status: parsed.status }));
    el.rendered = rec.body;
    const sole = this.blocks.size === 1 && !rec.body && !this.readOnly;
    if (sole) el.text.dataset.placeholder = PLACEHOLDER;
    else delete el.text.dataset.placeholder;
  }

  rerenderAll() {
    if (this.destroyed) return;
    for (const el of this.els.values()) el.rendered = null;
    this.relayout();
  }

  syncRoving() {
    let id = this.rovingId;
    const rec = id ? this.blocks.get(id) : null;
    if (rec) {
      // inside a collapsed block: the collapsed block itself is the tab stop
      const hidden = this.ancestors(rec).reverse().find((a) => a.collapsed);
      if (hidden) id = hidden.id;
    }
    if (!id || !this.els.has(id)) {
      const first = this.order(true)[0];
      id = first ? first.id : null;
    }
    for (const [bid, el] of this.els) el.text.tabIndex = bid === id ? 0 : -1;
  }

  setRoving(id) {
    this.rovingId = id;
    this.syncRoving();
  }

  // -------------------------------------------------------------------------
  // Editing
  // -------------------------------------------------------------------------

  current() {
    return this.editingId ? this.blocks.get(this.editingId) || null : null;
  }

  /** Expand collapsed ancestors so the block is on screen. */
  ensureVisible(id) {
    const rec = this.blocks.get(id);
    if (!rec) return;
    let changed = false;
    for (const a of this.ancestors(rec)) {
      if (a.collapsed) {
        a.collapsed = false;
        this.touch(a);
        changed = true;
      }
    }
    if (changed) this.relayout();
  }

  reveal(id) {
    const el = this.els.get(id);
    if (el && el.row.isConnected) el.row.scrollIntoView({ block: "nearest" });
  }

  /** Edit block id with the caret at pos: "start", "end", or a character offset. */
  edit(id, pos = "end") {
    if (this.readOnly || this.destroyed) return;
    const rec = this.blocks.get(id);
    if (!rec) return;
    this.ensureVisible(id);
    const input = this.input;
    this.relayoutDepth += 1;
    try {
      if (this.editingId && this.editingId !== id) this.commit(this.editingId);
      const el = this.blockEl(id);
      this.editingId = id;
      el.block.classList.add("is-editing");
      el.text.hidden = true;
      if (input.parentElement !== el.main) el.main.append(input);
      if (input.value !== rec.body) input.value = rec.body;
      input.placeholder = this.blocks.size === 1 && !rec.body ? PLACEHOLDER : "";
      if (document.activeElement !== input) input.focus({ preventScroll: true });
      const n = rec.body.length;
      const at = pos === "start" ? 0 : pos === "end" ? n : snapCaret(rec.body, Math.max(0, Math.min(n, Number(pos) || 0)));
      input.setSelectionRange(at, at);
    } finally {
      this.relayoutDepth -= 1;
    }
    this.autoHeight();
    this.setRoving(id);
    this.reveal(id);
  }

  /** Older engines without CSS field-sizing: grow the textarea to its content. */
  autoHeight() {
    if (!AUTO_HEIGHT || !this.input.isConnected) return;
    this.input.style.height = "auto";
    this.input.style.height = `${this.input.scrollHeight}px`;
  }

  /** Leave edit mode for one block: render it again (a server-normalized body shows now). */
  commit(id) {
    const rec = this.blocks.get(id);
    const el = this.els.get(id);
    if (this.editingId === id) this.editingId = null;
    if (rec && rec.serverBody != null) {
      if (!rec.dirty) {
        if (rec.serverBody !== rec.body) rec.body = rec.serverBody;
        if (rec.serverCopy) {
          rec.server = rec.serverCopy;
          rec.base = rec.serverCopy.updated_at || rec.base;
        }
      }
      rec.serverBody = null;
      rec.serverCopy = null;
    }
    if (el) {
      el.text.hidden = false;
      el.rendered = null;
      if (this.input.parentElement === el.main) {
        this.relayoutDepth += 1;
        try {
          this.input.remove();
        } finally {
          this.relayoutDepth -= 1;
        }
      }
    }
    if (rec && el) this.refreshRow(rec);
  }

  /** Stop editing (Escape or focus left the editor) and save at once. */
  stopEditing(focusRow = false) {
    const id = this.editingId;
    if (!id) return;
    this.commit(id);
    const el = this.els.get(id);
    if (focusRow && el) el.text.focus({ preventScroll: true });
    this.requestSave();
  }

  onBlur() {
    if (this.relayoutDepth || this.destroyed) return;
    setTimeout(() => {
      if (this.destroyed || this.relayoutDepth || !this.editingId) return;
      if (document.activeElement === this.input) {
        if (!document.hasFocus()) this.requestSave(); // the window lost focus; editing resumes when it is back
        return;
      }
      if (this.input.isConnected) this.stopEditing(false);
    }, 0);
  }

  onInput() {
    const rec = this.current();
    if (!rec) return;
    this.lastKeyAt = Date.now();
    const value = this.input.value;
    if (value === rec.body) return;
    const before = parseBlock(rec.body);
    const wasPlain = this.isPlain(rec);
    rec.body = value;
    this.touch(rec);
    const after = parseBlock(value);
    if (before.kind !== after.kind || before.level !== after.level || before.status !== after.status) this.refreshRow(rec);
    if (wasPlain !== this.isPlain(rec)) this.refreshMarkers(rec);
    if (value && this.input.placeholder) this.input.placeholder = "";
    this.autoHeight();
    const el = this.els.get(rec.id);
    if (el && el.text.dataset.placeholder) delete el.text.dataset.placeholder;
  }

  /** Character offset in the raw body for a point on the rendered text, or "end". */
  offsetFromPoint(el, x, y) {
    let node = null;
    let offset = 0;
    if (typeof document.caretPositionFromPoint === "function") {
      const p = document.caretPositionFromPoint(x, y);
      if (p) {
        node = p.offsetNode;
        offset = p.offset;
      }
    } else if (typeof document.caretRangeFromPoint === "function") {
      const r = document.caretRangeFromPoint(x, y);
      if (r) {
        node = r.startContainer;
        offset = r.startOffset;
      }
    }
    if (!node || !el.text.contains(node)) return "end";
    const hit = el.offsets.get(node);
    if (hit && !hit.atomic && node.nodeType === Node.TEXT_NODE) return hit.start + Math.min(offset, hit.end - hit.start);
    for (let n = node; n && n !== el.text; n = n.parentNode) {
      const m = el.offsets.get(n);
      if (m) return m.atomic ? m.end : m.start;
    }
    return "end";
  }

  handleMouseDown(e) {
    this.pendingClick = null;
    if (e.button !== 0 || this.readOnly || this.destroyed) return;
    const target = e.target instanceof Element ? e.target : null;
    if (!target || target.closest("a, button, input, textarea, select, label, .ed-gutter, .ed-marker, .ed-meta")) return;
    const row = target.closest(".ed-row");
    if (!row || !this.root.contains(row)) {
      if (target === this.root || target === this.list) {
        const visible = this.order(true);
        const last = visible[visible.length - 1];
        const lastEl = last && this.els.get(last.id);
        if (lastEl && e.clientY > lastEl.row.getBoundingClientRect().bottom) this.pendingClick = { id: last.id, pos: "end" };
      }
      return;
    }
    const id = row.parentElement.dataset.id;
    if (!id || id === this.editingId) return;
    const el = this.els.get(id);
    const pos = el && el.text.contains(target) ? this.offsetFromPoint(el, e.clientX, e.clientY) : "end";
    this.pendingClick = { id, pos };
  }

  handleMouseUp(e) {
    const pending = this.pendingClick;
    this.pendingClick = null;
    if (!pending || this.destroyed || e.button !== 0 || !this.blocks.has(pending.id)) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.anchorNode && this.root.contains(sel.anchorNode)) return; // selecting text to copy
    this.edit(pending.id, pending.pos);
  }

  focusRow(rec) {
    if (!rec) return;
    const el = this.els.get(rec.id);
    if (!el) return;
    this.setRoving(rec.id);
    el.text.focus({ preventScroll: true });
    this.reveal(rec.id);
  }

  /** Keys on a rendered block (keyboard users reach blocks with Tab, then move with the arrows). */
  onRowKeyDown(e, id) {
    if (e.isComposing || this.readOnly || e.defaultPrevented) return;
    const rec = this.blocks.get(id);
    if (!rec) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const plain = !ctrl && !e.altKey && !e.shiftKey;
    // Enter and Space press a button inside the line (the chip of a tag that is not created yet), not the line
    if ((e.key === "Enter" || e.key === " ") && plain && e.target !== e.currentTarget && e.target.closest("button")) return;
    const vertical = e.key === "ArrowUp" || e.key === "ArrowDown";
    const up = e.key === "ArrowUp";
    let handled = true;
    if ((e.key === "Enter" || e.key === "F2") && plain) this.edit(id, "end");
    else if (vertical && plain) this.focusRow(up ? this.prevVisible(id) : this.nextVisible(id));
    else if (e.key === "Enter" && ctrl && !e.altKey && !e.shiftKey) this.cycleTask(rec);
    else if ((e.key === "p" || e.key === "P") && ctrl && e.shiftKey && !e.altKey) this.togglePrivate(id);
    else if (vertical && e.altKey && !ctrl && !e.shiftKey) this.moveBlock(rec, up ? -1 : 1);
    else if (vertical && ctrl && !e.altKey && !e.shiftKey) this.toggleCollapse(id, up);
    else if (e.key === " " && plain && parseBlock(rec.body).kind === "task" && this.openedOn !== id) this.toggleDone(id);
    else {
      handled = false;
      if (e.key.length === 1 && !ctrl && !e.altKey) this.edit(id, "end"); // typing starts editing; the key lands in the text
    }
    if (handled) {
      e.preventDefault();
      e.stopPropagation();
    }
  }

  onKeyDown(e) {
    if (e.defaultPrevented || e.isComposing) return;
    const rec = this.current();
    if (!rec) return;
    this.lastKeyAt = Date.now();
    const key = e.key;
    const ctrl = e.ctrlKey || e.metaKey;
    const alt = e.altKey;
    const shift = e.shiftKey;
    const plain = !ctrl && !alt && !shift;
    const input = this.input;
    const collapsed = input.selectionStart === input.selectionEnd;
    const vertical = key === "ArrowUp" || key === "ArrowDown";
    const up = key === "ArrowUp";
    if (!vertical) this.goalX = null;
    if (key === "Enter" && ctrl && !alt && !shift) {
      e.preventDefault();
      this.cycleTask(rec);
    } else if (key === "Enter" && plain) {
      e.preventDefault();
      this.splitAt(rec);
    } else if (key === "Tab" && !ctrl && !alt) {
      e.preventDefault();
      if (shift) this.outdent(rec);
      else this.indent(rec);
    } else if ((key === "p" || key === "P") && ctrl && shift && !alt) {
      e.preventDefault();
      this.togglePrivate(rec.id);
    } else if (key === "Backspace" && plain && collapsed) {
      this.backspaceAt(rec, e);
    } else if (vertical && alt && !ctrl && !shift) {
      e.preventDefault();
      this.moveBlock(rec, up ? -1 : 1);
    } else if (vertical && ctrl && !alt && !shift) {
      e.preventDefault();
      this.toggleCollapse(rec.id, up);
    } else if (vertical && plain && collapsed) {
      this.lineNav(rec, up ? -1 : 1, e);
    } else if (key === "ArrowLeft" && plain && collapsed && input.selectionStart === 0) {
      const prev = this.prevVisible(rec.id);
      if (prev) {
        e.preventDefault();
        this.edit(prev.id, "end");
      }
    } else if (key === "ArrowRight" && plain && collapsed && input.selectionStart === input.value.length) {
      const next = this.nextVisible(rec.id);
      if (next) {
        e.preventDefault();
        this.edit(next.id, "start");
      }
    } else if (key === "Escape" && plain) {
      e.preventDefault();
      this.stopEditing(true);
    } else if ((key === "s" || key === "S") && ctrl && !alt && !shift) {
      e.preventDefault();
      this.requestSave();
    }
  }

  // -------------------------------------------------------------------------
  // Body changes and structure
  // -------------------------------------------------------------------------

  /** Replace [start, end) of the textarea through the browser's editing commands, so undo keeps working. */
  replaceInInput(start, end, text) {
    const input = this.input;
    start = snapCaret(input.value, start);
    end = Math.max(start, snapCaret(input.value, end));
    input.setSelectionRange(start, end);
    let ok = false;
    // execCommand edits whatever has focus, so it is only used while this textarea has it.
    if (document.activeElement === input) {
      try {
        ok = text ? document.execCommand("insertText", false, text) : start === end || document.execCommand("delete");
      } catch {
        ok = false;
      }
    }
    const expected = input.value.slice(0, start) + text;
    if (!ok || !input.value.startsWith(expected)) {
      input.setRangeText(text, start, end, "end");
      this.onInput();
    }
  }

  /** Set a block's body; when it is being edited the change goes through the textarea. */
  setBody(rec, body, caret = null) {
    if (rec.body === body) return;
    const wasPlain = this.isPlain(rec);
    if (this.editingId === rec.id && this.input.isConnected) {
      const old = this.input.value;
      let a = 0;
      while (a < old.length && a < body.length && old[a] === body[a]) a += 1;
      let b = 0;
      while (b < old.length - a && b < body.length - a && old[old.length - 1 - b] === body[body.length - 1 - b]) b += 1;
      this.replaceInInput(a, old.length - b, body.slice(a, body.length - b));
      if (this.input.value !== body) {
        this.input.value = body;
        this.onInput();
      }
      if (rec.body !== body) {
        rec.body = body;
        this.touch(rec);
      }
      if (caret != null) this.input.setSelectionRange(caret, caret);
      this.refreshRow(rec);
    } else {
      rec.body = body;
      this.touch(rec);
      this.refreshRow(rec);
    }
    if (wasPlain !== this.isPlain(rec)) this.refreshMarkers(rec);
  }

  /** Enter: split at the caret (see CONTRACTS 13 for the cases). */
  splitAt(rec) {
    const input = this.input;
    const body = rec.body;
    const s = snapCaret(body, input.selectionStart);
    const e = Math.max(s, snapCaret(body, input.selectionEnd));
    const parsed = parseBlock(body);
    const content = body.slice(parsed.prefixLen);
    if (parsed.prefixLen && !content.trim()) {
      this.setBody(rec, "", 0); // an empty task or heading becomes a plain bullet
      return;
    }
    if (s === e && e <= parsed.prefixLen && content.length) {
      const above = this.addRecord(this.newRecord({ parent_id: rec.parent_id, position: this.posBefore(rec), private: rec.private }));
      this.touch(above);
      this.relayout(); // the caret stays at the start of this block, which moved down
      return;
    }
    const head = body.slice(0, s);
    const tail = body.slice(e).replace(/^[ \t]+/, "");
    const atEnd = e === body.length;
    const childFirst = (this.hasKids(rec.id) && !rec.collapsed) || (parsed.kind === "heading" && atEnd);
    const prefix = parsed.kind === "task" ? "[ ] " : "";
    const position = childFirst ? this.firstChildPos(rec.id) : this.posAfter(rec);
    const next = this.newRecord({
      parent_id: childFirst ? rec.id : rec.parent_id,
      position,
      body: prefix + tail,
      private: rec.private,
    });
    if (head !== body) this.setBody(rec, head, head.length);
    this.addRecord(next);
    this.touch(next);
    this.relayout();
    this.edit(next.id, prefix.length);
  }

  /** Backspace at the start: drop a prefix, delete an empty block, or merge into the block above. */
  backspaceAt(rec, e) {
    const s = this.input.selectionStart;
    const parsed = parseBlock(rec.body);
    if (parsed.prefixLen && s <= parsed.prefixLen) {
      e.preventDefault();
      this.setBody(rec, rec.body.slice(parsed.prefixLen), 0);
      return;
    }
    if (s !== 0) return;
    e.preventDefault();
    if (!rec.body) {
      const prev = this.prevVisible(rec.id);
      const next = this.nextVisible(rec.id);
      this.removeBlock(rec);
      if (!this.blocks.size) {
        const blank = this.addRecord(this.newRecord({ pending: true }));
        this.relayout();
        this.edit(blank.id, 0);
        return;
      }
      this.relayout();
      if (prev && this.blocks.has(prev.id)) this.edit(prev.id, "end");
      else if (next && this.blocks.has(next.id)) this.edit(next.id, "start");
      else this.edit(this.order(true)[0].id, "start");
      return;
    }
    if (this.hasKids(rec.id)) return; // a block with children does not merge
    const prev = this.prevVisible(rec.id);
    if (!prev) return;
    if (this.effPrivate(rec) && !this.effPrivate(prev)) {
      toast("A private line can only join another private line.", { kind: "warn" });
      return;
    }
    const join = prev.body.length;
    prev.body += rec.body;
    this.touch(prev);
    this.removeBlock(rec);
    this.relayout();
    this.edit(prev.id, join);
  }

  /**
   * Delete a block; its children move up into its place (like the server's delete). Privacy never drops as
   * a side effect (SPEC 6): the privacy the children had through this block (its own flag, or the private
   * task it updates) becomes their own flag at once, so their text is never shown or sent as public, even
   * before the server answers. Privacy from the blocks above stays with them through their new parent.
   */
  removeBlock(rec) {
    const kids = this.childrenOf(rec.id).slice();
    if (kids.length) {
      const sibs = this.siblingsOf(rec);
      const next = sibs[sibs.indexOf(rec) + 1];
      const lo = rec.position;
      const hi = next ? next.position : rec.position + 1;
      const through = Boolean(rec.private || (rec.task_ref && rec.server && rec.server.eff_private));
      kids.forEach((k, j) => {
        k.parent_id = rec.parent_id;
        k.position = lo + ((hi - lo) * (j + 1)) / (kids.length + 1);
        k.private = k.private || through;
        this.touch(k);
      });
    }
    this.blocks.delete(rec.id);
    this.indexStale = true;
    if (this.editingId === rec.id) this.editingId = null;
    // A new block whose first save already went out may be stored by now: delete it too (an unknown id is
    // ignored), so the answer to that save cannot bring it back.
    if (!rec.isNew || rec.everSent) this.deletes.set(rec.id, rec.base);
    this.activatePending();
    this.scheduleSave();
  }

  indent(rec) {
    const sibs = this.siblingsOf(rec);
    const i = sibs.indexOf(rec);
    if (i <= 0) return;
    const prev = sibs[i - 1];
    rec.position = this.lastChildPos(prev.id);
    rec.parent_id = prev.id;
    this.indexStale = true;
    if (prev.collapsed) {
      prev.collapsed = false;
      this.touch(prev);
    }
    this.touch(rec);
    this.relayout();
    this.reveal(rec.id);
  }

  /** Shift+Tab: the block (with its children) becomes the next sibling of its parent. */
  outdent(rec) {
    const parent = this.parentOf(rec);
    if (!parent) return;
    const position = this.posAfter(parent);
    rec.parent_id = parent.parent_id || null;
    rec.position = position;
    this.indexStale = true;
    this.touch(rec);
    this.relayout();
    this.reveal(rec.id);
  }

  /** Alt+Up / Alt+Down: swap places with the previous or next sibling (children come along). */
  moveBlock(rec, dir, retry = true) {
    const sibs = this.siblingsOf(rec);
    const i = sibs.indexOf(rec);
    const other = sibs[i + dir];
    if (!other) return;
    const beyond = sibs[i + 2 * dir];
    let position = beyond ? (other.position + beyond.position) / 2 : other.position + dir;
    if (beyond && !isMid(Math.min(other.position, beyond.position), position, Math.max(other.position, beyond.position))) {
      if (!retry) return;
      this.renumber(rec.parent_id);
      this.moveBlock(rec, dir, false);
      return;
    }
    rec.position = position;
    this.indexStale = true;
    this.touch(rec);
    this.relayout();
    this.reveal(rec.id);
  }

  toggleCollapse(id, force) {
    const rec = this.blocks.get(id);
    if (!rec || !this.hasKids(id)) return;
    const next = force === undefined ? !rec.collapsed : Boolean(force);
    if (rec.collapsed === next) return;
    rec.collapsed = next;
    this.touch(rec);
    const editing = this.current();
    if (next && editing && editing !== rec && this.ancestors(editing).includes(rec)) this.edit(id, "end");
    this.relayout();
  }

  togglePrivate(id) {
    const rec = this.blocks.get(id);
    if (!rec) return;
    rec.private = !rec.private;
    this.touch(rec);
    this.relayout();
  }

  dismissConflict(id) {
    const rec = this.blocks.get(id);
    if (!rec || !rec.conflict_of) return;
    rec.conflict_of = null;
    this.touch(rec);
    this.refreshRow(rec);
    this.requestSave();
  }

  /** Caret for a new body whose prefix changed: same place in the text after the prefix. */
  shiftedCaret(oldBody, newBody) {
    if (!this.input.isConnected) return null;
    const a = parseBlock(oldBody).prefixLen;
    const b = parseBlock(newBody).prefixLen;
    return Math.max(b, this.input.selectionStart - a + b);
  }

  /**
   * Ctrl+Enter (and a click on a plain bullet's marker). A plain bullet with plain bullets under it becomes a task
   * with them as subtasks (makeTasks). Otherwise one block: not a task -> "[ ] "; open -> "[x] "; done or
   * dropped -> "[ ] ".
   */
  cycleTask(rec) {
    const below = this.isPlain(rec) ? this.plainBelow(rec) : [];
    if (below.length) {
      this.makeTasks(rec, below);
      return;
    }
    const parsed = parseBlock(rec.body);
    let body;
    if (parsed.kind !== "task") body = `[ ] ${parsed.kind === "heading" ? rec.body.slice(parsed.prefixLen) : rec.body}`;
    else body = statusBody(rec.body, parsed.status === "open" ? "done" : "open");
    this.setBody(rec, body, this.editingId === rec.id ? this.shiftedCaret(rec.body, body) : null);
    this.requestSave();
  }

  /**
   * rec and the plain bullets under it (any depth, folded ones too; headings, tasks, and updates between them stay
   * as they are) become open tasks: "[ ] " plus the same text, so ids, places, privacy, and tokens stay. One save
   * for all of them, then a toast with Undo.
   */
  makeTasks(rec, below) {
    const changes = [];
    this.markersLater = true;
    try {
      for (const r of [rec, ...below]) {
        const before = r.body;
        const after = `[ ] ${before}`;
        this.setBody(r, after, this.editingId === r.id ? this.shiftedCaret(before, after) : null);
        // rev: the revision holding the converted text; landed: a save of it (or of later text) reached the server
        changes.push({ id: r.id, before, after, rev: r.rev, landed: false });
      }
    } finally {
      this.markersLater = false;
    }
    this.relayout();   // every marker, once
    this.requestSave();
    if (this.undo) this.undo.toast.close();
    const undo = { changes, toast: null };
    undo.toast = toast(`Made a task with ${plural(below.length, "subtask")}.`, {
      actions: [{ label: "Undo", onClick: () => this.undoTasks(undo) }],
    });
    this.undo = undo;
  }

  /**
   * Undo makeTasks, in one save: a block that still has the text it was given gets its old text back; one edited
   * since keeps what was typed, without the task prefix (nothing typed is lost). A conflict moved some of it to
   * conflicting copies (undoConflict), and those are what Undo changes then.
   */
  undoTasks(undo) {
    if (this.undo === undo) this.undo = null;
    if (this.destroyed || this.readOnly) return;
    this.markersLater = true;
    try {
      for (const { id, before, after } of undo.changes) {
        const rec = this.blocks.get(id);
        if (!rec) continue;
        const body = rec.body === after ? before : rec.body.replace(TASK_RE, "");
        this.setBody(rec, body, this.editingId === id ? this.shiftedCaret(rec.body, body) : null);
      }
    } finally {
      this.markersLater = false;
    }
    this.relayout();   // every marker, once
    this.requestSave();
  }

  /** The open Undo's entry for a block, or null. */
  undoEntry(id) {
    return this.undo ? this.undo.changes.find((c) => c.id === id) || null : null;
  }

  /** A save of block id reached the server; from the converted text on (rev), Undo may change what it holds. */
  undoLanded(id, rev) {
    const ch = this.undoEntry(id);
    if (ch && rev >= ch.rev) ch.landed = true;
  }

  /**
   * A save of a converted block came back as a conflict: the server kept another window's text and put this
   * window's in the copy. Before the converted text reached the server, the block holds only the other window's
   * work, so Undo leaves it alone and puts the copy back instead. After, the other window wrote over the task this
   * conversion made, and Undo takes the prefix off both.
   */
  undoConflict(id, copyId) {
    const ch = this.undoEntry(id);
    if (!ch || this.undoEntry(copyId)) return;   // the same copy reported again (a save sent twice)
    if (ch.landed) {
      this.undo.changes.push({ ...ch, id: copyId });
    } else {
      ch.id = copyId;
      ch.landed = true;
    }
  }

  /** A click on a plain bullet's marker does what Ctrl+Enter does there; it never starts editing that row. */
  makeTaskAt(id, e) {
    const rec = this.blocks.get(id);
    if (!rec || this.readOnly || this.destroyed || !this.isPlain(rec)) return;
    const el = this.els.get(id);
    // A screen reader can put the focus on the button: it turns into a check box, so the focus goes to the row.
    const focused = Boolean(el && el.marker.contains(document.activeElement));
    this.lastMake = { id, at: e ? e.timeStamp : 0 };
    this.cycleTask(rec);
    if (focused) this.focusRow(rec);
  }

  /** The second click of a double click on a marker that just made a task: it does not check the new task off. */
  secondClick(id, e) {
    const made = this.lastMake;
    return Boolean(made && e && e.detail > 1 && made.id === id && e.timeStamp - made.at < 1000);
  }

  /** Checkbox: open -> done; done or dropped -> open. */
  toggleDone(id) {
    const rec = this.blocks.get(id);
    if (!rec) return;
    const parsed = parseBlock(rec.body);
    if (parsed.kind !== "task") return;
    this.setStatus(rec, parsed.status === "open" ? "done" : "open");
  }

  setStatus(rec, status) {
    const body = statusBody(rec.body, status);
    this.setBody(rec, body, this.editingId === rec.id ? this.shiftedCaret(rec.body, body) : null);
    return this.requestSave();
  }

  /** Up and Down at the first or last line move to the block above or below, keeping the column. */
  lineNav(rec, dir, e) {
    const input = this.input;
    const pos = input.selectionStart;
    const top = caretOffset(input, pos).top;
    const edge = caretOffset(input, dir < 0 ? 0 : input.value.length).top;
    if (dir < 0 ? top > edge + 1 : top < edge - 1) return;
    const target = dir < 0 ? this.prevVisible(rec.id) : this.nextVisible(rec.id);
    if (!target) return;
    e.preventDefault();
    const goal = this.goalX != null ? this.goalX : caretRect(input, pos).left;
    this.edit(target.id, dir < 0 ? "end" : "start");
    this.goalX = goal;
    const caret = this.caretAtX(goal, dir < 0 ? "last" : "first");
    input.setSelectionRange(caret, caret);
  }

  /** Offset on the first or last visual line of the textarea closest to viewport x. */
  caretAtX(x, which) {
    const input = this.input;
    const n = input.value.length;
    if (!n) return 0;
    const topAt = (i) => caretOffset(input, i).top;
    const leftAt = (i) => caretOffset(input, i).left;
    const lineTop = topAt(which === "first" ? 0 : n);
    let lo = 0;
    let hi = n;
    if (which === "first") {
      let a = 0;
      let b = n;
      while (a < b) {
        const m = Math.ceil((a + b) / 2);
        if (topAt(m) <= lineTop + 1) a = m;
        else b = m - 1;
      }
      hi = a;
    } else {
      let a = 0;
      let b = n;
      while (a < b) {
        const m = Math.floor((a + b) / 2);
        if (topAt(m) >= lineTop - 1) b = m;
        else a = m + 1;
      }
      lo = a;
    }
    const relX = x - input.getBoundingClientRect().left + input.scrollLeft;
    let a = lo;
    let b = hi;
    while (a < b) {
      const m = Math.floor((a + b) / 2);
      if (leftAt(m) < relX) a = m + 1;
      else b = m;
    }
    if (a > lo && Math.abs(leftAt(a - 1) - relX) <= Math.abs(leftAt(a) - relX)) a -= 1;
    return snapCaret(input.value, a);
  }

  /**
   * Multi-line paste: the first line joins this block, the rest become blocks with their indentation.
   * Pasted at the start of a block with text (before a task or heading prefix too), the lines go above it
   * as their own blocks, like Enter there. One line with a trailing line break (an Excel cell, a
   * triple-clicked paragraph) pastes as one line, without the break. Text that starts with its own task
   * marker ("[ ] ", "- [ ] ", "* [ ] ", "+ [ ] ", maybe after spaces), pasted on a line that is only "[ ] " with
   * the caret after it (Enter after a task), replaces that marker, so the line keeps one: the pasted one.
   */
  onPaste(e) {
    let rec = this.current();
    if (!rec || !e.clipboardData) return;
    const text = e.clipboardData.getData("text/plain");
    if (!text) return;
    const input = this.input;
    const ownMarker = rec.body === NEW_TASK && input.selectionStart === NEW_TASK.length
      && input.selectionEnd === NEW_TASK.length && PASTED_TASK_RE.test(text);
    const oneLine = text.replace(/[\r\n]+$/, "");
    if (!/[\r\n]/.test(oneLine)) {
      if (ownMarker) {
        e.preventDefault();
        this.replaceInInput(0, input.value.length, oneLine.replace(PASTED_TASK_RE, NEW_TASK));
      } else if (oneLine && oneLine !== text) {
        e.preventDefault();
        this.replaceInInput(input.selectionStart, input.selectionEnd, oneLine);
      }
      return; // otherwise one line: the browser pastes it
    }
    const items = splitOutline(text);
    if (!items.length) return;
    e.preventDefault();
    const parsed = parseBlock(rec.body);
    const content = rec.body.slice(parsed.prefixLen);
    const s0 = snapCaret(rec.body, input.selectionStart);
    if (s0 === snapCaret(rec.body, input.selectionEnd) && s0 <= parsed.prefixLen && content.length) {
      this.pasteAbove(rec, items);
      return;
    }
    if (/^[ \t\xa0]*\r?\n/.test(text) && content.trim() && input.selectionStart === rec.body.length) {
      this.splitAt(rec); // text that starts with a line break goes below, as if Enter came first
      rec = this.current();
      if (!rec) return;
    }
    const s = ownMarker ? 0 : snapCaret(rec.body, input.selectionStart);   // splitOutline took the spaces and bullet off
    const tail = rec.body.slice(Math.max(s, snapCaret(rec.body, input.selectionEnd)));
    this.replaceInInput(s, rec.body.length, items[0].text);
    if (rec.body !== input.value) {
      rec.body = input.value;
      this.touch(rec);
    }
    const chain = [rec];
    let last = rec;
    for (const item of items.slice(1)) {
      const depth = Math.min(item.depth, chain.length);
      let parentId;
      let position;
      if (depth === 0) {
        parentId = chain[0].parent_id;
        position = this.posAfter(chain[0]);
      } else {
        const parent = chain[depth - 1];
        parentId = parent.id;
        position = this.lastChildPos(parent.id);
        if (parent.collapsed) {
          parent.collapsed = false;
          this.touch(parent);
        }
      }
      last = this.addRecord(this.newRecord({ parent_id: parentId, position, body: item.text, private: rec.private }));
      this.touch(last);
      chain[depth] = last;
      chain.length = depth + 1;
    }
    if (last === rec) {
      if (tail) this.replaceInInput(input.value.length, input.value.length, tail);
      input.setSelectionRange(input.value.length - tail.length, input.value.length - tail.length);
      return;
    }
    const caret = last.body.length;
    last.body += tail;
    this.relayout();
    this.edit(last.id, caret);
  }

  /** Pasted lines as new blocks above rec (keeping their indentation); rec keeps its text, id, and the caret. */
  pasteAbove(rec, items) {
    const chain = [];
    for (const item of items) {
      const depth = Math.min(item.depth, chain.length);
      let parentId;
      let position;
      if (depth === 0) {
        parentId = rec.parent_id;
        position = this.posBefore(rec);
      } else {
        const parent = chain[depth - 1];
        parentId = parent.id;
        position = this.lastChildPos(parent.id);
      }
      const added = this.addRecord(this.newRecord({ parent_id: parentId, position, body: item.text, private: rec.private }));
      this.touch(added);
      chain[depth] = added;
      chain.length = depth + 1;
    }
    this.relayout(); // the caret stays at the start of this block, which moved down
  }

  // -------------------------------------------------------------------------
  // Saving
  // -------------------------------------------------------------------------

  /** Template and placeholder blocks are saved together with the first real edit. */
  activatePending() {
    for (const rec of this.blocks.values()) {
      if (rec.pending) {
        rec.pending = false;
        rec.rev += 1;
        rec.dirty = true;
      }
    }
  }

  touch(rec) {
    this.activatePending();
    rec.pending = false;
    rec.rev += 1;
    rec.dirty = true;
    this.scheduleSave();
  }

  hasPending() {
    if (this.deletes.size) return true;
    for (const rec of this.blocks.values()) if (rec.dirty && !rec.pending) return true;
    return false;
  }

  scheduleSave() {
    if (this.readOnly) return;
    this.journalSoon();
    this.noteSaveState();
    clearTimeout(this.saveTimer);
    if (!this.failures && this.pendingIsLarge()) {
      // Too big for the pagehide keepalive: save now, so closing the window soon after loses nothing.
      this.saveTimer = null;
      this.requestSave();
      return;
    }
    this.saveTimer = setTimeout(() => {
      this.saveTimer = null;
      this.requestSave();
    }, SAVE_IDLE_MS);
  }

  /**
   * After a change or a save's answer: "saved" when nothing is left unsaved, else "failed" while the last save
   * failed, else "saving". A new state goes out as "save-state" with the day's state over its editors (daySaveState).
   */
  noteSaveState() {
    if (this.readOnly) return;
    const next = !this.hasPending() ? "saved" : this.failures ? "failed" : "saving";
    // A flush with nothing to send (leaving the day, a refetch) before any change here says nothing
    if (next === this.saveState || (next === "saved" && !this.saveState)) return;
    this.saveState = next;
    this.stateAt = nowIso();
    const day = daySaveState(this.day);
    if (day) emit("save-state", day);
  }

  /**
   * Keep the save queue (the ops the next save would send, each with its base) in the crash journal, once at
   * the end of the current task: before the window could die, after every change and every answer. An empty
   * queue removes the journal.
   */
  journalSoon() {
    if (this.readOnly || this.journalQueued) return;
    this.journalQueued = true;
    queueMicrotask(() => {
      this.journalQueued = false;
      const batch = this.buildBatch();
      saveJournal(this.clientId, this.day, batch ? batch.ops : null);
    });
  }

  /** UTF-8 size of the request that would save everything unsaved now (0 when nothing is). */
  batchBytes() {
    const batch = this.buildBatch();
    return batch ? utf8Length(JSON.stringify({ client_id: this.clientId, ops: batch.ops })) : 0;
  }

  pendingIsLarge() {
    let chars = 0;
    let n = 0;
    for (const rec of this.blocks.values()) {
      if (rec.dirty && !rec.pending) {
        chars += rec.body.length;
        n += 1;
      }
    }
    if (chars * 3 + n * 300 <= LARGE_BATCH) return false;   // cheap bound: at most 3 bytes per UTF-16 unit
    return this.batchBytes() > LARGE_BATCH;
  }

  /** Unsaved text that the pagehide keepalive would not get to the server (see unsavedAnywhere). */
  atRisk() {
    if (this.readOnly || !this.hasPending()) return false;
    if (this.failures > 0 || this.offline) return true;
    return this.batchBytes() > KEEPALIVE_LIMIT;
  }

  /** Save now (or right after the request in flight). Resolves true when nothing is left unsaved. */
  requestSave() {
    clearTimeout(this.saveTimer);
    this.saveTimer = null;
    this.wantSave = true;
    return this.run();
  }

  run() {
    if (!this.running) this.running = this.loop();
    return this.running;
  }

  async loop() {
    await null; // run() stores this promise before any work happens
    try {
      while (this.wantSave) {
        this.wantSave = false;
        const batch = this.buildBatch();
        if (!batch) continue;
        const ok = await this.send(batch);
        if (!ok) break;
      }
    } finally {
      this.running = null;
    }
    this.noteSaveState();
    return !this.hasPending();
  }

  /** Upserts in document order (parents first), then deletes. */
  buildBatch() {
    const ops = [];
    const sent = new Map();
    for (const rec of this.order(false)) {
      if (!rec.dirty || rec.pending) continue;
      const block = {
        id: rec.id,
        parent_id: rec.parent_id && this.blocks.has(rec.parent_id) ? rec.parent_id : null,
        position: rec.position,
        body: wellFormed(rec.body),
        private: rec.private,
        collapsed: rec.collapsed,
        task_ref: rec.task_ref,
        conflict_of: rec.conflict_of,
      };
      ops.push({ op: "upsert", base: rec.base, block });
      sent.set(rec.id, { rev: rec.rev, block });
    }
    const deleted = [];
    for (const [id, base] of this.deletes) {
      ops.push({ op: "delete", id, base });
      deleted.push(id);
    }
    return ops.length ? { ops, sent, deleted } : null;
  }

  postOps(ops) {
    this.markSent(ops);
    return post(`/api/days/${this.day}/ops`, { client_id: this.clientId, ops }, { quiet: true });
  }

  /** Records whose upsert is on its way to the server (removeBlock deletes them even while still new). */
  markSent(ops) {
    for (const op of ops) {
      const rec = op.op === "upsert" ? this.blocks.get(op.block.id) : null;
      if (rec) rec.everSent = true;
    }
  }

  async send(batch) {
    let res;
    try {
      res = await this.postOps(batch.ops);
    } catch (err) {
      if (refused(err) && batch.ops.length > 1) return this.sendEach(batch);
      this.saveFailed(err);
      return false;
    }
    this.saveWorked();
    this.applyResponse(batch, res || {});
    this.afterSave();
    return true;
  }

  /**
   * The server refused a whole batch (400): send its ops one at a time, in order (parents first), so one
   * block it cannot store never holds back the others. The refused ones stay unsaved and are retried.
   */
  async sendEach(batch) {
    let refusal = null;
    const held = new Set();   // refused blocks: their children wait with them, so the outline stays as typed
    for (const op of batch.ops) {
      const id = op.op === "upsert" ? op.block.id : op.id;
      if (op.op === "upsert" && op.block.parent_id && held.has(op.block.parent_id)) {
        held.add(id);
        continue;
      }
      const one = {
        ops: [op],
        sent: new Map(op.op === "upsert" && batch.sent.has(id) ? [[id, batch.sent.get(id)]] : []),
        deleted: op.op === "delete" ? [id] : [],
      };
      let res;
      try {
        res = await this.postOps(one.ops);
      } catch (err) {
        if (refused(err)) {
          refusal = err;
          held.add(id);
          continue;
        }
        this.saveFailed(err);   // the server went away or failed: everything still unsaved is retried later
        return false;
      }
      this.applyResponse(one, res || {});
    }
    if (refusal) {
      this.saveFailed(refusal);
      return false;
    }
    this.saveWorked();
    this.afterSave();
    return true;
  }

  saveWorked() {
    this.offline = false;
    this.lastError = null;
    this.refusals = 0;
    this.refusalStatus = 0;
    if (this.failures) {
      this.failures = 0;
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
      clearBanner(this.saveBannerId());
    }
  }

  afterSave() {
    this.noteSaveState();
    if (this.destroyed) {
      // A closed editor finished saving in the background: a day view showing this day again refetches
      // (closedEditor: the text came from this window, so an empty today's template is not kept).
      emit("day-remote-changed", { date: this.day, closedEditor: true });
    }
    if (this.destroyed && !this.hasPending()) {
      live.delete(this);
      if (this.zombieHide) {
        window.removeEventListener("pagehide", this.zombieHide);
        this.zombieHide = null;
      }
    }
  }

  saveFailed(err) {
    this.failures += 1;
    this.lastError = err || null;
    const status = (err && err.status) || 0;
    this.offline = !status;   // day.js keeps the day open while the server cannot be reached
    // A refusal is the server's answer to this text: the same one 3 times in a row ends the automatic tries.
    if (status >= 400 && status < 500) {
      this.refusals = status === this.refusalStatus ? this.refusals + 1 : 1;
      this.refusalStatus = status;
    } else {
      this.refusals = 0;
      this.refusalStatus = 0;
    }
    clearTimeout(this.retryTimer);
    this.retryTimer = null;
    if (this.refusals < REFUSALS) {
      const backoff = RETRY_MS[Math.min(this.failures - 1, RETRY_MS.length - 1)];
      this.retryTimer = setTimeout(() => {
        this.retryTimer = null;
        if (this.hasPending()) this.requestSave();
      }, this.offline ? Math.min(backoff, OFFLINE_RETRY_MS) : backoff);
    }
    this.noteSaveState();
    this.showSaveBanner();
  }

  /** The open editor's banner is "editor-save"; a closed one still saving has its own, so neither clears the other's. */
  saveBannerId() {
    return this.destroyed ? `${SAVE_BANNER}-${this.seq}` : SAVE_BANNER;
  }

  /**
   * The banner of the last failed save. A closed editor's names its day and has Show, which opens that
   * day again, and Copy the text while an unsaved line has text (copyUnsaved): once the day is closed, no screen
   * shows its text, and a refusal can repeat. After the same refusal 3 times the automatic tries have stopped, so it
   * says to click Try again.
   */
  showSaveBanner() {
    const err = this.lastError;
    const day = fmt.date(this.day);
    const stopped = this.refusals >= REFUSALS;
    let text;
    if (this.offline) {
      const what = this.destroyed ? `Your notes for ${day} are safe in this window and save` : "Your typing is safe in this window and saves";
      text = `SAM Daybook is not running. ${what} when the app is back. Do not reload this window.`;
    } else {
      const reason = String((err && err.message) || "").replace(/[.\s]+$/, "") || "the server refused the change";
      if (this.destroyed) {
        text = `Notes for ${day} not saved yet: ${reason}. They stay in this window`
          + (stopped ? ". Click Try again to send them again." : ", and the app keeps trying.");
      } else {
        text = `Not saved yet: ${reason}. Your text stays in this window`
          + (stopped ? ". Click Try again to send it again." : ", and the app keeps trying.");
      }
    }
    const actions = [{ label: "Try again", onClick: () => this.requestSave() }];
    if (this.destroyed) {
      actions.push({ label: "Show", onClick: () => navigate(`#/day/${this.day}`) });
      if (this.unsavedLines().length) actions.push({ label: "Copy the text", onClick: () => this.copyUnsaved() });
    }
    banner(this.saveBannerId(), { kind: "error", text, actions });
  }

  /**
   * The lines not saved yet, as they read in the note: in outline order, each as typed (a task keeps its "[ ] ", tags
   * and dates stay as typed), with two spaces of indent per level below the least indented of them (as a pasted
   * outline or the day template reads it); a line break inside a line (Shift+Enter) gets the same indent. Lines with
   * no text are left out; [] when none has text.
   */
  unsavedLines() {
    const lines = [];
    for (const rec of this.order(false)) {
      if (rec.dirty && !rec.pending && rec.body.trim()) lines.push({ depth: this.ancestors(rec).length, body: rec.body });
    }
    const top = Math.min(...lines.map((l) => l.depth));
    return lines.map((l) => {
      const indent = "  ".repeat(l.depth - top);
      return l.body.split("\n").map((part) => indent + part).join("\n");
    });
  }

  /** Copy the text (a closed editor's banner): the unsaved lines go to the clipboard; a toast says how it went. */
  async copyUnsaved() {
    const lines = this.unsavedLines();
    if (!lines.length) return;                // saved since the banner was drawn: the save clears the banner too
    if (await copyText(lines.join("\n"))) toast(`Copied ${plural(lines.length, "unsaved line")}.`, { kind: "success" });
    else toast("Could not copy the unsaved lines. They stay in this window.", { kind: "error" });
  }

  applyResponse(batch, res) {
    const byId = new Map();
    for (const b of res.blocks || []) if (b && b.id) byId.set(b.id, b);
    const conflicts = (res.conflicts || []).filter((c) => c && c.id && c.copy_id);
    const conflictIds = new Set(conflicts.map((c) => c.id));
    const copyIds = new Set(conflicts.map((c) => c.copy_id));
    const kept = new Set(res.kept || []);
    for (const id of batch.deleted) if (!kept.has(id)) this.deletes.delete(id);
    for (const id of res.deleted || []) this.deletes.delete(id);

    for (const sb of byId.values()) {
      if (conflictIds.has(sb.id) || copyIds.has(sb.id) || (sb.day && sb.day !== this.day)) continue;
      const rec = this.blocks.get(sb.id);
      if (!rec) {
        if (kept.has(sb.id)) this.deletes.delete(sb.id); // the delete was refused: the block comes back
        if (!this.deletes.has(sb.id)) this.addRecord(this.fromServer(sb));
        continue;
      }
      this.takeServer(rec, sb, batch.sent.get(sb.id));
    }

    for (const { id, copy_id: copyId } of conflicts) {
      this.undoConflict(id, copyId);
      const rec = this.blocks.get(id);
      const sb = byId.get(id);
      const sc = byId.get(copyId);
      const sent = batch.sent.get(id);
      const latest = rec ? { body: rec.body, rev: rec.rev } : null;
      if (rec && sb) {
        rec.server = sb;
        rec.base = sb.updated_at || rec.base;
        rec.isNew = false;
        rec.dirty = false;
        rec.serverBody = null;
        rec.serverCopy = null;
        this.applyServer(rec, sb);
      }
      if (!sc || this.blocks.has(copyId)) continue;
      const copy = this.addRecord(this.fromServer(sc));
      if (latest && sent && latest.rev !== sent.rev && latest.body !== sc.body) {
        copy.body = latest.body; // typed after the save went out: that text belongs to the copy too
        this.touch(copy);
      }
      if (this.editingId === id && !this.destroyed) {
        const caret = this.input.selectionStart;
        this.relayout();
        this.edit(copyId, caret);
      }
    }

    this.journalSoon();
    if (!this.destroyed) {
      this.relayout();      // the lock and the place of every returned block, the focused one included
      const notes = [];
      if (conflicts.length) notes.push(conflictNote(conflicts.length));
      if (kept.size) {
        const one = kept.size === 1;
        notes.push(`${plural(kept.size, "line")} you deleted ${one ? "was" : "were"} changed in another window, so ${one ? "it was" : "they were"} kept.`);
      }
      if (notes.length) banner(CONFLICT_BANNER, { kind: "warn", text: notes.join(" ") });
    }
    emit("day-saved", { date: this.day, tasksChanged: Boolean(res.tasks_changed), counts: res.counts || null });
    if (res.tasks_changed) emit("tasks-changed", { date: this.day });
  }

  /**
   * Take one block from a save answer (conflicts are handled apart). The server's privacy and placement always
   * count, the block being edited included: a save from an outdated window never lowers privacy, so the server
   * may answer private for a block this editor sent as not private, and it moves a block whose parent another
   * window deleted to the top level. Left out, the next save of the focused block (with a fresh base) would
   * make it public again (SPEC 6). Only the focused block's body waits until the block is left (normalized
   * text shows on blur), so the caret and typed text stay. Changes made here after the save went out stay too;
   * they are sent next, on top of what the server decided.
   * sent: {rev, block} when this record was in the batch.
   */
  takeServer(rec, sb, sent) {
    const editing = this.editingId === rec.id;
    const body = sb.body || "";
    const prev = rec.server;
    rec.isNew = false;
    const take = () => {
      rec.server = sb;
      rec.base = sb.updated_at || rec.base;
      rec.serverCopy = null;
    };
    if (sent) {
      // The server stored what was sent (or kept what it had, with the same text): its copy is the next base.
      take();
      this.undoLanded(rec.id, sent.rev);
      if (rec.rev === sent.rev) {
        rec.dirty = false;
        if (editing) rec.serverBody = body;
        this.applyServer(rec, sb, { body: !editing });
      } else {
        this.takeDecisions(rec, sb, sent.block);
      }
      return;
    }
    // Not in this batch (moved by a delete, a kept block, ...). A later save from here builds on the server's
    // copy only when it holds the text this editor has (or last knew): else that save stays based on the old
    // copy, so it becomes a conflicting copy instead of writing over another window's text.
    if (!rec.dirty) {
      if (editing && body !== rec.body) {
        rec.serverBody = body;
        rec.serverCopy = sb;        // taken with the text when the block is left unchanged (commit)
        this.applyServer(rec, sb, { body: false });
        return;
      }
      take();
      this.applyServer(rec, sb, { body: !editing });
      return;
    }
    if (prev && body === (prev.body || "")) take();
    this.takeDecisions(rec, sb, prev);
  }

  /**
   * A record changed here after ref (what was sent, or the last server copy) keeps its changes, and takes what
   * the server decided against ref: privacy it kept, and a move (a parent another window deleted). A move is
   * taken only while the record still sits where ref had it.
   */
  takeDecisions(rec, sb, ref) {
    const was = ref || {};
    if (sb.private && !was.private) rec.private = true;
    if (!ref) return;
    const parent = sb.parent_id || null;
    const position = Number(sb.position) || 0;
    const refParent = was.parent_id || null;
    const refPosition = Number(was.position) || 0;
    const here = rec.parent_id && this.blocks.has(rec.parent_id) ? rec.parent_id : null;
    if ((parent !== refParent || position !== refPosition) && here === refParent && rec.position === refPosition) {
      rec.parent_id = parent;
      rec.position = position;
      this.indexStale = true;
    }
  }

  /** Copy the server's fields into a record (and its rendering); body: false keeps the text being edited. */
  applyServer(rec, sb, { body = true } = {}) {
    const before = `${rec.parent_id}|${rec.position}`;
    rec.parent_id = sb.parent_id || null;
    rec.position = Number(sb.position) || 0;
    if (body) rec.body = sb.body || "";
    rec.private = Boolean(sb.private);
    rec.collapsed = Boolean(sb.collapsed);
    rec.task_ref = sb.task_ref || null;
    rec.conflict_of = sb.conflict_of || null;
    if (before !== `${rec.parent_id}|${rec.position}`) this.indexStale = true;
  }

  // -------------------------------------------------------------------------
  // Public API (CONTRACTS 13)
  // -------------------------------------------------------------------------

  /** Save everything now; resolves true when nothing is left unsaved (false after a failed save). */
  flush() {
    return this.requestSave();
  }

  /**
   * pagehide: send what is unsaved with fetch keepalive (the X-Daybook headers included). Edge refuses a
   * keepalive body over 64 KiB (UTF-8 bytes), so a bigger batch sends the ops that fit (parents first) and
   * tries a normal save for the rest. Big batches save at once while typing, and beforeunload asks first
   * while one is unsaved, so little or nothing is left for this.
   */
  flushKeepalive() {
    const batch = this.buildBatch();
    if (!batch) return false;
    const url = `/api/days/${this.day}/ops`;
    const body = { client_id: this.clientId, ops: batch.ops };
    if (utf8Length(JSON.stringify(body)) <= KEEPALIVE_LIMIT) {
      this.markSent(body.ops);
      postKeepalive(url, body);
      return true;
    }
    const ops = [];
    let size = utf8Length(JSON.stringify({ client_id: this.clientId, ops: [] }));
    for (const op of batch.ops) {
      const n = utf8Length(JSON.stringify(op)) + 1;
      if (size + n > KEEPALIVE_LIMIT) continue;
      ops.push(op);
      size += n;
    }
    if (ops.length) {
      this.markSent(ops);
      postKeepalive(url, { client_id: this.clientId, ops });
    }
    this.requestSave();
    return true;
  }

  /**
   * Jump to a block: expand its parents, edit it, and highlight it briefly when asked.
   * opts {highlight, edit: false (focus the row only), caret: offset (default the end), scroll: false}
   */
  focusBlock(id, opts = {}) {
    const rec = this.blocks.get(id);
    if (!rec || this.destroyed) return false;
    this.ensureVisible(id);
    if (this.readOnly || opts.edit === false) this.focusRow(rec);
    else this.edit(id, opts.caret != null ? opts.caret : "end");
    const el = this.els.get(id);
    if (el) {
      if (opts.scroll !== false) el.row.scrollIntoView({ block: "center" });
      if (opts.highlight) {
        el.row.classList.remove("flash");
        void el.row.offsetWidth;
        el.row.classList.add("flash");
        setTimeout(() => el.row.classList.remove("flash"), 1700);
      }
    }
    return true;
  }

  /**
   * Keyboard focus on the day's last block row (roving focus, not edit mode), or on an empty day on its first
   * block (the placeholder or the template's first line): typing a character then edits that block, adding at
   * its end, and Enter edits it (SPEC 13, keyboard first). The page does not scroll; editing brings the block
   * into view. Returns true when the row has focus. Until that row loses focus, Space is typing there too: the
   * user did not pick the row, so Space must not check its task off (it used to scroll the page).
   */
  focusLast() {
    if (this.destroyed) return false;
    const list = this.order(true);
    const rec = list.length && list.every((r) => r.pending) ? list[0] : list[list.length - 1];
    const el = rec ? this.els.get(rec.id) : null;
    if (!el || !el.text.isConnected) return false;
    this.setRoving(rec.id);
    el.text.focus({ preventScroll: true });
    if (document.activeElement !== el.text) return false;
    this.openedOn = rec.id;
    el.text.addEventListener("blur", () => {
      if (this.openedOn === rec.id) this.openedOn = null;
    }, { once: true });
    return true;
  }

  hasBlock(id) {
    return this.blocks.has(id);
  }

  /** Radar check box: set a task's status in the note and save at once. */
  setTaskStatus(id, status) {
    const rec = this.blocks.get(id);
    if (!rec) return Promise.resolve(false);
    return this.setStatus(rec, status);
  }

  /**
   * Take blocks from the server: update clean blocks, insert new ones, and with {full: true} remove clean
   * blocks missing from the list. Dirty, focused, and unsaved blocks are never touched.
   * On an empty today the day template is still on screen, unsaved. When the first real block arrives
   * (quick add, Update, Make task, a record note), the template stays and is saved ahead of it, so the
   * day gets its starter lines (SPEC 7.1). keepTemplate: false (the blocks came from this window's own
   * earlier editor, which already had the day's text) drops it, and a lone empty placeholder always goes.
   */
  syncFromServer(list, { full = false, keepTemplate = true } = {}) {
    if (!Array.isArray(list) || this.destroyed) return;
    const seen = new Set();
    let newest = "";
    for (const sb of list) {
      if (!sb || !sb.id || sb.deleted_at || (sb.day && sb.day !== this.day)) continue;
      seen.add(sb.id);
      if (sb.updated_at && sb.updated_at > newest) newest = sb.updated_at;
      const rec = this.blocks.get(sb.id);
      if (!rec) {
        if (!this.deletes.has(sb.id)) this.addRecord(this.fromServer(sb));
        continue;
      }
      if (rec.dirty || rec.pending || rec.id === this.editingId) continue;
      if (rec.base && sb.updated_at && sb.updated_at < rec.base) continue; // an older copy than ours
      rec.server = sb;
      rec.base = sb.updated_at || rec.base;
      rec.isNew = false;
      this.applyServer(rec, sb);
    }
    if (full && !this.running) {
      for (const rec of Array.from(this.blocks.values())) {
        if (seen.has(rec.id) || rec.dirty || rec.isNew || rec.pending || rec.id === this.editingId) continue;
        if (rec.base && newest && rec.base > newest) continue; // saved after this list was read
        this.blocks.delete(rec.id);
        this.indexStale = true;
      }
    }
    const real = Array.from(this.blocks.values()).some((r) => !r.pending);
    const pending = Array.from(this.blocks.values()).filter((r) => r.pending);
    const template = pending.length > 1 || pending.some((r) => r.body);
    if (real && template && keepTemplate && !this.readOnly) {
      const tops = this.childrenOf(null);
      const firstReal = tops.find((r) => !r.pending);
      const lines = tops.filter((r) => r.pending);
      const base = firstReal ? firstReal.position : lines.length + 1;
      lines.forEach((rec, i) => {
        rec.position = base - lines.length + i;
      });
      this.indexStale = true;
      this.activatePending();
      this.scheduleSave();
    } else if (real) {
      for (const rec of pending) {
        if (rec.id !== this.editingId) {
          this.blocks.delete(rec.id);
          this.indexStale = true;
        }
      }
    } else if (!this.blocks.size && !this.readOnly) {
      this.seedEmptyDay();
    }
    this.relayout();
  }

  /** True while a block is focused and a key was pressed in the last 5 seconds. */
  isTyping() {
    return Boolean(this.editingId) && document.activeElement === this.input && Date.now() - this.lastKeyAt < TYPING_MS;
  }

  destroy() {
    if (this.destroyed) return;
    if (this.editingId) this.commit(this.editingId);
    this.destroyed = true;
    if (this.ac) this.ac.detach();
    for (const off of this.unsubs) off();
    this.unsubs = [];
    this.root.removeEventListener("mousedown", this.onMouseDown);
    document.removeEventListener("mouseup", this.onMouseUp, true);
    document.removeEventListener("visibilitychange", this.onVisibility);
    clearBanner(CONFLICT_BANNER);
    if (this.undo) this.undo.toast.close();   // its Undo works on this editor's blocks only
    this.undo = null;
    if (this.failures) clearBanner(SAVE_BANNER);   // the open editor's banner; a closed one shows its own
    if (this.hasPending()) {
      // Never drop text: keep saving in the background until the server has it (it stays in live till then).
      if (this.failures) this.showSaveBanner();    // its own banner now, naming its day
      this.zombieHide = () => this.flushKeepalive();
      window.addEventListener("pagehide", this.zombieHide);
      this.requestSave();
    } else {
      live.delete(this);
      clearTimeout(this.saveTimer);
      clearTimeout(this.retryTimer);
    }
    this.root.replaceChildren();
    this.root.classList.remove("editor", "is-readonly");
  }
}

/**
 * Mount the outline editor for a day.
 *   rootEl   element to fill
 *   opts     {day: "YYYY-MM-DD", blocks: [Block] (GET /api/days/<day>), readOnly}
 * Returns the editor: flush(), flushKeepalive(), focusBlock(id, {highlight}), focusLast(), hasBlock(id),
 * setTaskStatus(id, status), syncFromServer(blocks, {full}), isTyping(), destroy(), and the
 * read-only flag offline (true while the last save failed because the server could not be reached).
 */
export function createEditor(rootEl, opts = {}) {
  return new Editor(rootEl, opts);
}
