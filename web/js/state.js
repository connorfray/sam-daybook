// state.js: app-wide state, a tiny event bus, and lookups over categories and people.
//
// Events (emit / on):
//   "today-changed" {today, previous}      the date rolled over (midnight check)
//   "day-shown" {date}                      the day view shows a date
//   "day-saved" {date, tasksChanged}        the editor saved a batch
//   "tasks-changed"                         any task changed (radar refreshes)
//   "day-remote-changed" {date}             the server created or changed blocks of that day: refetch
//   "categories-changed", "people-changed", "settings-changed" {key, value, settings}, "sync-changed"
//   "sources-changed" {sources}             state.sources was replaced (a settings save, or Settings read them)
//   "radar-asof" {asOf | null}
// Additions: "radar-toggle" {force} (ask main.js to show or hide the radar), "radar-collapsed" {collapsed},
//   "app-stopped" (after Quit; stop timers).

import { get, patch, setInstallId } from "./api.js";
import { nameKey } from "./util.js";

export const state = {
  app: null,
  version: null,
  today: null,          // "YYYY-MM-DD" (server's today, then the midnight check)
  now: null,            // ISO timestamp from the last bootstrap
  profile: null,        // profile name, e.g. "acceptance"
  installId: null,      // this database's install id (bootstrap install_id). It names the crash journals and the recent
                        // vendors and topics, so a window never takes another copy's (copies can share a port, and
                        // so Edge's localStorage), and every request after bootstrap (api.js X-Daybook-Install)
  settings: {},
  categories: [],       // [Category]
  people: [],           // [Person]
  sync: null,           // {mode, global} from bootstrap, then the full /api/sync/status object
  feed: null,           // {as_of, warnings}
  backup: null,         // daily backup {last_date, folder, error, mirror_last_date, mirror_error, stale}, from
                        // bootstrap, then from each GET /api/settings (Settings reads it fresh)
  sources: null,        // {mirror, vendors, tracker, matrix, people_seed}: {state, path}, the mirror also
                        // last_written_at; state not_set_up | found | will_be_created | not_found | not_reachable.
                        // From bootstrap, then each settings save (the PATCH answer) and GET /api/settings
  setup: null,          // first-run card {needs_name, suggested_mirror} from bootstrap; needs_name follows a saved name
  appOnRemovableDrive: false,   // bootstrap app_on_removable_drive: this copy runs from a USB drive (Today's banner)
  currentDay: null,     // day shown by the day view, or null
  currentEditor: null,  // the day view's editor, or null
  radarAsOf: null,      // "YYYY-MM-DD" when the radar shows a past day, else null
  stopped: false,       // true after Quit
};

// ---------------------------------------------------------------------------
// Looks
// ---------------------------------------------------------------------------

// Setting look (the server's app.SETTING_CHOICES): [value, the name Settings shows]. Classic is the app with no
// data-look attribute; each of the others has its colors, shape and type in css/looks.css.
export const LOOKS = [["classic", "Classic"], ["paper", "Paper"], ["vivid", "Vivid"], ["editorial", "Editorial"],
  ["blueprint", "Blueprint"], ["pixel", "Pixel"]];

/** value when it is one of LOOKS, else classic: a look this window does not know is drawn as Classic. */
export function lookName(value) {
  return LOOKS.some(([name]) => name === value) ? value : "classic";
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

const handlers = new Map();

/** Subscribe; returns a function that unsubscribes. */
export function on(event, fn) {
  if (!handlers.has(event)) handlers.set(event, new Set());
  handlers.get(event).add(fn);
  return () => off(event, fn);
}

export function off(event, fn) {
  const set = handlers.get(event);
  if (set) set.delete(fn);
}

/** Call every handler synchronously; one failing handler does not stop the others. */
export function emit(event, data) {
  const set = handlers.get(event);
  if (!set) return;
  for (const fn of Array.from(set)) {
    try {
      fn(data);
    } catch (err) {
      console.error(`Handler for "${event}" failed`, err);
    }
  }
}

// ---------------------------------------------------------------------------
// Lookups
// ---------------------------------------------------------------------------

let catsById = new Map();
let catsByKey = new Map();
let peopleById = new Map();
let peopleByKey = new Map();

function setCategories(list) {
  state.categories = Array.isArray(list) ? list : [];
  catsById = new Map();
  catsByKey = new Map();
  for (const c of state.categories) catsById.set(Number(c.id), c);
  for (const c of state.categories) catsByKey.set(nameKey(c.name), c);
  for (const c of state.categories) {
    for (const alias of c.aliases || []) {
      const key = nameKey(alias);
      if (!catsByKey.has(key)) catsByKey.set(key, c);
    }
  }
}

function setPeople(list) {
  state.people = Array.isArray(list) ? list : [];
  peopleById = new Map();
  peopleByKey = new Map();
  for (const p of state.people) {
    peopleById.set(Number(p.id), p);
    peopleByKey.set(nameKey(p.name), p);
  }
}

export function catById(id) {
  if (id == null) return null;
  return catsById.get(Number(id)) || null;
}

/**
 * Category for a tag value (name or alias, case-insensitive), or null.
 * A possessive "Quillstream's" that does not match falls back to "Quillstream" (parse.resolve_category_value).
 */
export function resolveCategory(name) {
  return resolveCategoryToken(name).category;
}

/** Like resolveCategory, plus the leftover suffix: {category, suffix} ("'s" for the possessive fallback). */
export function resolveCategoryToken(name) {
  if (name == null) return { category: null, suffix: "" };
  const value = String(name).trim();
  if (!value) return { category: null, suffix: "" };
  const direct = catsByKey.get(nameKey(value));
  if (direct) return { category: direct, suffix: "" };
  if (value.toLowerCase().endsWith("'s") && value.length > 2) {
    const base = catsByKey.get(nameKey(value.slice(0, -2)));
    if (base) return { category: base, suffix: value.slice(-2) };
  }
  return { category: null, suffix: "" };
}

export function personById(id) {
  if (id == null) return null;
  return peopleById.get(Number(id)) || null;
}

/** Person by name, case-insensitive, or null. */
export function resolvePerson(name) {
  if (name == null) return null;
  return peopleByKey.get(nameKey(name)) || null;
}

// ---------------------------------------------------------------------------
// Loading
// ---------------------------------------------------------------------------

/** GET /api/bootstrap and fill state. Throws ApiError when the server cannot be reached. */
export async function loadBootstrap() {
  const b = await get("/api/bootstrap");
  state.app = b.app ?? null;
  state.version = b.version ?? null;
  state.profile = b.profile ?? null;
  state.installId = b.install_id ?? null;
  setInstallId(state.installId);        // every later request names it: another copy's server refuses this window
  state.today = b.today ?? null;
  state.now = b.now ?? null;
  // the bootstrap's fy_quarter is not kept: the day header counts its quarter from settings.fiscal_year_start_month
  state.settings = b.settings || {};
  setCategories(b.categories || []);
  setPeople(b.people || []);
  state.sync = b.sync || null;
  state.feed = b.feed || null;
  state.backup = b.backup || null;
  state.sources = b.sources || null;
  state.setup = b.setup || null;
  state.appOnRemovableDrive = b.app_on_removable_drive === true;
  return b;
}

/** Replace state.sources with fresh states (bootstrap shape) and emit "sources-changed". */
export function setSources(sources) {
  if (!sources || typeof sources !== "object") return;
  state.sources = sources;
  emit("sources-changed", { sources });
}

/**
 * False only when the source's path is not set up (state.sources[name].state "not_set_up"): the screens then hide
 * what needs it. A path that is set counts, found or not (its own warning says what is wrong), and so does a source
 * whose state is not known.
 */
export function sourceSetUp(name) {
  const source = state.sources && state.sources[name];
  return !(source && source.state === "not_set_up");
}

export async function refreshCategories() {
  const r = await get("/api/categories");
  setCategories((r && r.items) || []);
  emit("categories-changed", { categories: state.categories });
  return state.categories;
}

export async function refreshPeople() {
  const r = await get("/api/people");
  setPeople((r && r.items) || []);
  emit("people-changed", { people: state.people });
  return state.people;
}

/** GET /api/sync/status into state.sync (mode, global, vendors, events, counts). */
export async function refreshSync() {
  const r = await get("/api/sync/status");
  state.sync = { ...(state.sync || {}), ...(r || {}) };
  emit("sync-changed", { sync: state.sync });
  return state.sync;
}

/**
 * Save one setting: updates state at once (emits "settings-changed"), then PATCH /api/settings.
 * On failure the old value comes back and null is returned (api.js shows the toast); never throws.
 * The answer's source states replace state.sources ("sources-changed"), and a saved name ends the first run.
 */
export async function saveSetting(key, value) {
  return saveSettings({ [key]: value });
}

/** Save several settings in one PATCH (same behavior as saveSetting). */
export async function saveSettings(patchObj) {
  const keys = Object.keys(patchObj || {});
  if (!keys.length) return null;
  const previous = {};
  for (const k of keys) previous[k] = state.settings[k];
  state.settings = { ...state.settings, ...patchObj };
  for (const k of keys) emit("settings-changed", { key: k, value: patchObj[k], settings: state.settings });
  try {
    const r = await patch("/api/settings", patchObj);
    if (r && r.settings) {
      state.settings = { ...state.settings, ...r.settings };
      if (state.setup && "user_name" in r.settings) {
        state.setup = { ...state.setup, needs_name: !String(r.settings.user_name || "").trim() };
      }
    }
    if (r && r.sources) setSources(r.sources);
    return r;
  } catch {
    state.settings = { ...state.settings, ...previous };
    for (const k of keys) emit("settings-changed", { key: k, value: previous[k], settings: state.settings });
    return null;
  }
}

/** Set the radar's as-of day (null for now) and emit "radar-asof". */
export function setRadarAsOf(asOf) {
  state.radarAsOf = asOf || null;
  emit("radar-asof", { asOf: state.radarAsOf });
}

/** Ask the shell to show or hide the radar panel (force: true shows, false hides, undefined toggles). */
export function toggleRadar(force) {
  emit("radar-toggle", { force });
}
