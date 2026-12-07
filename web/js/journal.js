// journal.js: a crash journal for note edits the server has not confirmed yet (SPEC 6: nothing is lost).
//
// Every editor keeps its save queue (the ops it would send now, each with its base) in localStorage under
// "daybook.journal.<editor client id>": written whenever the queue changes, removed once the server has
// confirmed everything. Every window (page load) writes a heartbeat, "daybook.hb.<owner>", every few seconds
// and removes it on pagehide and after Quit. A journal whose owner has no heartbeat, or one older than 30 s
// (5 minutes while that window is hidden, since browsers throttle the timers of hidden windows), belongs to a
// window that crashed or was killed before its pagehide flush. Another window replays it: its ops go
// through the normal ops route as the editor that wrote them, so the server's rules apply. A body the server
// already has changes nothing (the same client is never stale), and a block another window changed since
// gets a conflicting copy, never a silent overwrite. A journal is dropped once the server took it; a failed
// replay keeps it, shows a save banner, and tries again later: with the next check (5 s) while the server does not
// answer, and at once when it answers again ("connection-restored"); after an error answer, 5 s, 15 s, 30 s,
// 1 minute, then every 2 minutes. Gone windows are replayed at launch before the first view loads, and every few
// seconds after that.
//
// localStorage is per origin, and two copies of the app on one PC (or two profiles) can use the same port at
// different times. So a journal names the install id of the database its window wrote for, and a window replays
// only journals of its own install: another copy's notes are never sent to this database, and stay for that copy.
// A journal written before install ids names only its profile, and is replayed when the profile matches.

import { uuid, plural } from "./util.js";
import { clientId, post } from "./api.js";
import { state, on, emit } from "./state.js";
import { banner, clearBanner } from "./ui.js";

/** This page load. With the window id it names the owner of every journal this page writes. */
export const PAGE_ID = uuid().slice(0, 8);
export const OWNER = `${clientId}:${PAGE_ID}`;
export const BEAT_MS = 5000;          // heartbeat interval
export const STALE_MS = 30000;        // a window whose heartbeat is older than this is gone
// A hidden window (minimized, or a background tab) may beat only once a minute (browsers throttle its timers),
// so its heartbeat says so ("h") and it counts as gone only after this long.
export const HIDDEN_STALE_MS = 5 * 60000;
export const JOURNAL_PREFIX = "daybook.journal.";
export const BEAT_PREFIX = "daybook.hb.";
const FORGET_MS = 24 * 3600 * 1000;   // heartbeats this old are removed
const RETRY_MS = [5000, 15000, 30000, 60000, 120000];   // waits after an error answer (none while unreachable)
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const REPLAY_BANNER = "editor-replay";
const CONFLICT_BANNER = "editor-conflict";

function store() {
  try {
    return window.localStorage || null;
  } catch {
    return null;    // storage can be switched off; the editors still hold their text and keep saving
  }
}

function readJson(ls, key) {
  try {
    const raw = ls.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

let leaving = false;        // after pagehide or Quit this window no longer beats

/** Write this window's heartbeat: the time, and "h" while the window is hidden. */
export function beat() {
  const ls = store();
  if (!ls || leaving || state.stopped) return;
  try {
    ls.setItem(BEAT_PREFIX + OWNER, `${Date.now()}${document.hidden ? "h" : ""}`);
  } catch {
    // storage full: other windows see this one as gone and replay its journals (the same ops, as its editors)
  }
}

/** This window is going away (pagehide, Quit): other windows may replay its journals at once. */
function leave() {
  leaving = true;
  const ls = store();
  if (!ls) return;
  try {
    ls.removeItem(BEAT_PREFIX + OWNER);
  } catch {
    // ignore
  }
}

/**
 * Keep an editor's save queue: ops (upserts and deletes, each with its base) for one day, or remove the
 * journal when there is nothing left to save. client is the editor's client id (it names the journal).
 */
export function saveJournal(client, day, ops) {
  const ls = store();
  if (!ls || !client) return;
  const key = JOURNAL_PREFIX + client;
  try {
    if (!ops || !ops.length) {
      ls.removeItem(key);
      return;
    }
    const text = JSON.stringify({ v: 1, profile: state.profile || null, install: state.installId || null, owner: OWNER,
      client, day, at: Date.now(), ops });
    beat();
    try {
      ls.setItem(key, text);
    } catch {
      forgetOld(ls, Date.now());     // make room, then try once more
      ls.setItem(key, text);
    }
  } catch {
    // best effort: the editor still holds the text and keeps saving it
  }
}

// ---------------------------------------------------------------------------
// Replay
// ---------------------------------------------------------------------------

const tries = new Map();   // journal key -> {n, next}: a failed replay waits before the next try
let running = null;
let timer = null;

/** Start the heartbeat and the replay checks (once, after bootstrap). Resolves when the first replay is done. */
export function startJournal() {
  if (timer) return running || Promise.resolve(0);
  beat();
  timer = setInterval(() => {
    if (state.stopped) return;
    beat();
    replayOrphans();
  }, BEAT_MS);
  // At once when the window hides (the heartbeat says so) or comes back (before anything is typed).
  document.addEventListener("visibilitychange", beat);
  document.addEventListener("resume", beat);
  window.addEventListener("focus", beat);
  window.addEventListener("pageshow", (e) => {
    if (e.persisted && !state.stopped) leaving = false;     // back from the back-forward cache
    beat();
  });
  window.addEventListener("pagehide", leave);
  on("app-stopped", () => {
    clearInterval(timer);
    leave();
  });
  // The server answers again: journals it could not take are tried now, not at the next check.
  on("connection-restored", () => {
    if (!state.stopped) replayOrphans();
  });
  return replayOrphans();
}

/**
 * Replay every journal of a window that is gone (see the top of this file). opts.force skips the wait after
 * a failed try. Resolves with the number of journals tried.
 */
export function replayOrphans(opts = {}) {
  if (!running) {
    running = replayAll(Boolean(opts.force)).finally(() => {
      running = null;
    });
  }
  return running;
}

/** Time of a heartbeat value ("1793781050943", or "1793781050943h" from a hidden window), 0 when unreadable. */
function beatTime(raw) {
  return parseInt(String(raw || ""), 10) || 0;
}

/**
 * No heartbeat, or one older than STALE_MS (HIDDEN_STALE_MS for a hidden window). One a day ahead of this
 * clock comes from a clock that was wrong.
 */
function gone(ls, owner, now) {
  const raw = String(ls.getItem(BEAT_PREFIX + owner) || "");
  const at = beatTime(raw);
  const limit = raw.endsWith("h") ? HIDDEN_STALE_MS : STALE_MS;
  return !at || now - at > limit || at - now > FORGET_MS;
}

function valid(j) {
  return Boolean(j) && typeof j.owner === "string" && typeof j.client === "string" && j.client
    && DAY_RE.test(String(j.day || "")) && Array.isArray(j.ops) && j.ops.length > 0;
}

/**
 * The journal was written for this database: its install id is this window's, or, for a journal from before install
 * ids (none in it), its profile is this window's.
 */
function ownJournal(j) {
  if (j.install != null) return Boolean(state.installId) && j.install === state.installId;
  return Boolean(j.profile) && j.profile === state.profile;
}

function orphans(ls, now, force) {
  const out = [];
  for (let i = 0; i < ls.length; i += 1) {
    const key = ls.key(i);
    if (!key || !key.startsWith(JOURNAL_PREFIX)) continue;
    const j = readJson(ls, key);
    if (!valid(j) || j.owner === OWNER) continue;
    if (!ownJournal(j)) continue;            // another copy's or another profile's notes: never sent here
    if (!gone(ls, j.owner, now)) continue;                      // its window is alive and saves them itself
    const t = tries.get(key);
    if (t && now < t.next && !force) continue;
    out.push({ key, j });
  }
  // Newest first: when two gone editors saved the same block, the newer text stays in the block and the older
  // one becomes the conflicting copy, as when a closed editor's late save meets newer text.
  return out.sort((a, b) => (Number(b.j.at) || 0) - (Number(a.j.at) || 0));
}

async function replayAll(force) {
  const ls = store();
  if (!ls || state.stopped || !state.profile) return 0;
  const now = Date.now();
  const list = orphans(ls, now, force);
  let failure = null;
  let conflicts = 0;
  let tasksChanged = false;
  const days = [];
  for (const { key, j } of list) {
    if (state.stopped) return 0;
    const r = await replayOne(ls, key, j);
    conflicts += r.conflicts;
    tasksChanged = tasksChanged || r.tasksChanged;
    if (r.sent && !days.includes(j.day)) days.push(j.day);
    if (r.failure) {
      failure = r.failure;
      const t = tries.get(key) || { n: 0, next: 0 };
      t.n += 1;
      // No answer: the next check tries again ("connection-restored" at once); an error answer waits.
      t.next = r.failure.status ? Date.now() + RETRY_MS[Math.min(t.n - 1, RETRY_MS.length - 1)] : 0;
      tries.set(key, t);
    } else {
      tries.delete(key);
    }
  }
  forgetOld(ls, now);
  for (const key of Array.from(tries.keys())) {
    if (ls.getItem(key) == null) tries.delete(key);            // replayed by another window, or confirmed
  }
  for (const day of days) emit("day-remote-changed", { date: day });
  if (tasksChanged) emit("tasks-changed", { date: days[0] || null });
  if (conflicts) banner(CONFLICT_BANNER, { kind: "warn", text: conflictNote(conflicts) });
  if (failure) showFailure(failure);
  else if (!tries.size) clearBanner(REPLAY_BANNER);
  return list.length;
}

/** The server answered and refused the request itself (bad input), as opposed to failing or being away. */
function refused(err) {
  return Boolean(err) && (err.status === 400 || err.status === 422);
}

/**
 * Send one journal as its editor would have: the whole batch, or, when the server refuses the batch, one op
 * at a time, parents first (children of a refused block wait with it). Ops it still refuses stay in the
 * journal. Returns {failure, conflicts, tasksChanged, sent}.
 */
async function replayOne(ls, key, j) {
  const url = `/api/days/${j.day}/ops`;
  const out = { failure: null, conflicts: 0, tasksChanged: false, sent: false };
  const take = (res) => {
    out.sent = true;
    out.conflicts += ((res && res.conflicts) || []).length;
    out.tasksChanged = out.tasksChanged || Boolean(res && res.tasks_changed);
  };
  try {
    take(await post(url, { client_id: j.client, ops: j.ops }, { quiet: true }));
    finish(ls, key, j, []);
    return out;
  } catch (err) {
    if (!refused(err) || j.ops.length < 2) {
      out.failure = err;
      return out;
    }
  }
  const left = [];
  const held = new Set();
  let away = null;
  for (const op of j.ops) {
    const id = op && op.op === "upsert" ? op.block && op.block.id : op && op.id;
    const parent = op && op.op === "upsert" && op.block ? op.block.parent_id : null;
    if (away || (parent && held.has(parent))) {
      held.add(id);
      left.push(op);
      continue;
    }
    try {
      take(await post(url, { client_id: j.client, ops: [op] }, { quiet: true }));
    } catch (err) {
      if (refused(err)) out.failure = out.failure || err;
      else away = err;          // the server went away or failed: keep this op and the ones after it
      held.add(id);
      left.push(op);
    }
  }
  if (away) out.failure = away;
  finish(ls, key, j, left);
  return out;
}

/** Drop the journal, or keep only the ops not saved yet; leave it alone if its window wrote it again meanwhile. */
function finish(ls, key, j, left) {
  const current = readJson(ls, key);
  if (!current || current.at !== j.at || current.owner !== j.owner) return;
  try {
    if (left.length) ls.setItem(key, JSON.stringify({ ...j, ops: left }));
    else ls.removeItem(key);
  } catch {
    // ignore: the next try sends the same ops again, which changes nothing the server already has
  }
}

/** The banner when another window's change made conflicting copies (the editor's save answer, or a replay). */
export function conflictNote(n) {
  return `Another SAM Daybook window changed ${plural(n, "line")}. Both versions are kept; yours is marked Conflicting `
    + "copy. Delete the one you do not want.";
}

function showFailure(err) {
  const offline = !err || !err.status;
  const reason = String((err && err.message) || "").replace(/[.\s]+$/, "") || "the server refused the change";
  banner(REPLAY_BANNER, {
    kind: "error",
    text: offline
      ? "SAM Daybook is not running. Notes from a window that closed are safe in Edge on this PC and save when the app is back."
      : `Notes from a window that closed are not saved yet: ${reason}. They are safe in Edge on this PC, and the app keeps trying.`,
    actions: [{ label: "Try again", onClick: () => replayOrphans({ force: true }) }],
  });
}

/** Remove heartbeats of windows gone for a day (their journals, if any, are still replayed). */
function forgetOld(ls, now) {
  try {
    const old = [];
    for (let i = 0; i < ls.length; i += 1) {
      const key = ls.key(i);
      if (!key || !key.startsWith(BEAT_PREFIX) || key === BEAT_PREFIX + OWNER) continue;
      const at = beatTime(ls.getItem(key));
      if (!at || Math.abs(now - at) > FORGET_MS) old.push(key);
    }
    for (const key of old) ls.removeItem(key);
  } catch {
    // ignore
  }
}
