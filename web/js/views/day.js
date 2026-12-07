// views/day.js: the Day view (SPEC 7.1), route #/day/YYYY-MM-DD.
//
// Header (weekday date, FY quarter, the note's save state from editor.js "save-state": "Saving", "Saved 3:42 PM",
// or "Not saved" with Try again, now counts labeled "Now:" on any other day than today, previous and
// next day, Today, date picker), the
// Coming up strip (GET /api/coming-up: soonest first, 8 visible with Show more, past-due notice dates
// in red, Make task for feed dates, category chips, collapsible with setting coming_up_collapsed; while neither
// renewal source is set up (state.sources), a foot line that says so in place of the warnings and the as-of),
// a quiet banner on any day other than today, on today a banner while this copy runs from a removable drive
// (state.appOnRemovableDrive), one while the daily backup is stale (state.backup) and one while the folder
// Claude reads is set but cannot be reached (state.sources), the first-run card on today while no name is set
// (views/firstrun.js, state.setup), and the outline editor (editor.js).
//
// Sets state.currentDay and state.currentEditor; beforeLeave flushes the editor.
// Query ?focus=<block id> focuses and highlights that block once the note is loaded. Otherwise the day's last
// block row takes keyboard focus (not edit mode) unless a text field, dialog, or popover has it; while the
// first-run card shows, its name field takes focus instead, and once the card is done the note does.
// Emits "day-shown" {date}. Handles "day-remote-changed" {date, focus?} for this day (flush, refetch,
// editor.syncFromServer, then focus), "radar-counts" (header counts), "sources-changed" and "today-changed".

import { h, fmt, addDays, parseIso, toIso, daysBetween, debounce, nameKey } from "../util.js";
import { icon, iconButton, chip, catChip, toast, datePicker, emptyState, loadProblem } from "../ui.js";
import { state, on, emit, saveSetting, catById, sourceSetUp } from "../state.js";
import { get, post } from "../api.js";
import { navigate } from "../router.js";
import { createEditor, daySaveState, flushAll } from "../editor.js";
import { firstRunCard } from "./firstrun.js";

const VISIBLE = 8;
const enc = encodeURIComponent;
// Coming up while neither renewal source is set up: this foot line in place of warnings and the as-of
const NO_RENEWAL_SOURCE = "Renewal dates are not set up. Add a renewals tracker in Settings, Renewal dates.";
const MIRROR_GONE = new Set(["not_found", "not_reachable"]);   // set, but missing or no answer within 1 s
const ON_THE_DRIVE = "SAM Daybook is running from a removable drive. Your notes are saved on this PC. To keep the app "
  + "on this PC, quit, then run Set up SAM Daybook on the drive.";

function cleanDate(value) {
  const s = String(value || "");
  return /^\d{4}-\d{2}-\d{2}$/.test(s) && toIso(parseIso(s)) === s ? s : null;
}

/**
 * Today's banner while this copy runs from a removable drive (someone started it on the USB drive instead of
 * running Set up; bootstrap app_on_removable_drive), else null. The notes are on this PC; the app is not.
 */
function removableBanner() {
  if (!state.appOnRemovableDrive) return null;
  return h(
    "div",
    { class: "banner warn day-banner day-removable-banner", role: "status" },
    icon("triangle-alert", { cls: "banner-icon" }),
    h("div", { class: "banner-text", text: ON_THE_DRIVE }),
  );
}

/**
 * Today's banner while the daily backup is stale (backups.Backups.status: the newest backup on this PC is more
 * than 2 days old, or there is none and the last try failed), else null.
 */
function backupBanner() {
  const b = state.backup;
  if (!b || !b.stale) return null;
  const when = b.last_date ? `The last backup is from ${fmt.date(b.last_date)}.` : "No backup has been made yet.";
  return h(
    "div",
    { class: "banner warn day-banner day-backup-banner", role: "status" },
    icon("triangle-alert", { cls: "banner-icon" }),
    h("div", { class: "banner-text", text: `${when} SAM Daybook tries again every 10 minutes; details are in Settings, App.` }),
  );
}

/** Today's banner while the folder Claude reads is set but missing or not answering (state.sources), else null. */
function mirrorBanner() {
  const m = state.sources && state.sources.mirror;
  if (!m || !m.path || !MIRROR_GONE.has(m.state)) return null;
  return h(
    "div",
    { class: "banner warn day-banner day-mirror-banner", role: "status" },
    icon("triangle-alert", { cls: "banner-icon" }),
    h("div", { class: "banner-text", text: `The folder Claude reads cannot be reached: ${m.path}. Check it in Settings, Paths.` }),
    h(
      "div",
      { class: "banner-actions" },
      h("button", { type: "button", class: "btn small", text: "Open Settings", onClick: () => navigate("#/settings") }),
    ),
  );
}

/** Focus a block in the shown note, or go to its day and focus it there. */
function showBlock(day, id) {
  if (state.currentEditor && state.currentDay === day) emit("day-remote-changed", { date: day, focus: id });
  else navigate(`#/day/${day}?focus=${enc(id)}`);
}

/**
 * True when nothing else holds the keyboard: focus is on the page itself or on something that just went away,
 * not in a text field (search, quick add, Settings), a dialog, a popover, or a menu.
 */
function keyboardIsFree() {
  const a = document.activeElement;
  if (!a || a === document.body || a === document.documentElement || !a.isConnected) return true;
  if (a.closest("#overlays, .popover, .menu, .modal, [role='dialog'], [role='menu']")) return false;
  return !(a.isContentEditable || a.matches("input, textarea, select"));
}

export async function mount(el, params = {}, query = {}) {
  const day = cleanDate(params.date);
  if (!day) {
    el.append(h(
      "div",
      { class: "page view-placeholder" },
      emptyState("That date is not valid."),
      h("p", {}, h("a", { href: "#/today", text: "Go to Today" })),
    ));
    return {};
  }
  state.currentDay = day;
  emit("day-shown", { date: day });

  const offs = [];
  let editor = null;
  let gone = false;
  let syncing = null;       // a running day-remote-changed refetch
  let again = false;        // another change arrived while syncing
  let focusAfter = null;    // block to focus once the refetch is merged
  let fromClosedEditor = false;   // a refetch was asked for by this window's own earlier editor of this day

  // -- header ----------------------------------------------------------------
  const countsEl = h("p", { class: "day-counts" });
  const todayBtn = h("button", {
    type: "button",
    class: "btn small day-today",
    text: "Today",
    title: "Today (Alt+Home)",
    onClick: () => navigate("#/today"),
  });
  const pickBtn = iconButton("calendar", "Go to a date", () => datePicker(pickBtn, {
    value: day,
    label: "Go to a date",
    placement: "bottom-end",
    onPick: (iso) => {
      if (iso && iso !== day) navigate(`#/day/${iso}`);
    },
  }));
  pickBtn.setAttribute("aria-haspopup", "dialog");
  // Not a live region: every save while typing would be read out. A failed save also shows an alert banner.
  const saveStatus = h("span", { class: "day-save-status", tabindex: "-1", hidden: true });
  // The fiscal quarter counts from Settings, Fiscal year starts in (fiscal_year_start_month), and follows a change
  const quarter = () => fmt.fyQuarter(day, state.settings.fiscal_year_start_month);
  const fyEl = h("span", { class: "day-fy", text: quarter() });
  const header = h(
    "header",
    { class: "day-header" },
    h(
      "div",
      { class: "day-heading" },
      h(
        "div",
        { class: "day-titlebar" },
        h("h1", { class: "day-title", text: fmt.weekdayDate(day) }),
        // The quarter and the save status go under the date together when they do not fit beside it, and the
        // status keeps its place before the first change (day.css), so the first save adds no line under the typing
        h("span", { class: "day-titlebar-meta" }, fyEl, saveStatus),
      ),
      countsEl,
    ),
    h(
      "div",
      { class: "day-nav", role: "group", "aria-label": "Change day" },
      iconButton("chevron-left", "Previous day (Alt+Left)", () => navigate(`#/day/${addDays(day, -1)}`)),
      todayBtn,
      iconButton("chevron-right", "Next day (Alt+Right)", () => navigate(`#/day/${addDays(day, 1)}`)),
      pickBtn,
    ),
  );
  const bannerSlot = h("div", { class: "day-banner-slot" });
  const setupSlot = h("div", { class: "day-setup-slot" });
  const coming = comingUp();
  const editorEl = h("div", { class: "day-editor" });
  el.append(h("div", { class: "page day-page" }, header, bannerSlot, setupSlot, coming.el, editorEl));

  // The header counts are always for now (CONTRACTS 6: get_day counts are today's). On any other day they say so,
  // "Now: 14 open, ...", so they are not read as that day's beside an As of radar.
  let lastCounts = null;
  function renderCounts(c) {
    if (!c) return;
    lastCounts = c;
    const now = day !== state.today;
    if (now) countsEl.title = `Tasks now, not as of ${fmt.date(day)}`;
    else countsEl.removeAttribute("title");
    const parts = [
      h("span", { text: `${c.open} open` }),
      ", ",
      h("span", { class: c.overdue ? "is-overdue" : null, text: `${c.overdue} overdue` }),
      ", ",
      h("span", { text: `${c.waiting} waiting` }),
    ];
    if (now) parts.unshift(h("span", { class: "day-counts-now", text: "Now: " }));
    countsEl.replaceChildren(...parts);
  }

  function renderDayState() {
    const isToday = day === state.today;
    todayBtn.disabled = isToday;
    bannerSlot.replaceChildren(...(isToday ? [removableBanner(), backupBanner(), mirrorBanner()].filter(Boolean) : [h(
      "div",
      { class: "banner info day-banner", role: "status" },
      icon("info", { cls: "banner-icon" }),
      h("div", { class: "banner-text", text: `Viewing ${fmt.date(day)}. Edits save to that day.` }),
    )]));
    renderCounts(lastCounts);   // the "Now:" label follows the date (midnight while this note stays open)
  }

  /**
   * How saving this day's notes stands (editor.js daySaveState): nothing before a change in this window, "Saving",
   * "Saved 3:42 PM", or "Not saved" with Try again (every editor still holding text tries at once).
   */
  let shownSave = null;
  function renderSaveStatus(s) {
    const st = (s && s.state) || null;
    const words = { saved: `Saved ${fmt.time(s && s.at)}`, saving: "Saving", failed: "Not saved" };
    const text = words[st] || "";
    if (text === shownSave) return;           // the same words: the Try again button and its focus stay
    shownSave = text;
    const hadFocus = saveStatus.contains(document.activeElement);
    saveStatus.hidden = !text;
    saveStatus.classList.toggle("is-failed", st === "failed");
    if (st === "failed") {
      const retry = h("button", {
        type: "button", class: "btn small", text: "Try again", onClick: () => flushAll().catch(() => {}),
      });
      saveStatus.replaceChildren(h("span", { text }), retry);
    } else {
      saveStatus.textContent = text;
    }
    // Try again worked and went away: the keyboard stays here, on the words that say so
    if (hadFocus && !saveStatus.contains(document.activeElement)) saveStatus.focus({ preventScroll: true });
  }

  /** The first-run card on today while no name is set (state.setup); kept as it is while it shows. */
  function renderSetup() {
    const wanted = day === state.today && Boolean(state.setup && state.setup.needs_name);
    if (!wanted) setupSlot.replaceChildren();
    else if (!setupSlot.firstElementChild) {
      setupSlot.append(firstRunCard({ suggestedMirror: state.setup.suggested_mirror || "", onDone: setupDone }));
    }
  }

  /** Start went through: the card goes and the keyboard moves to the note (its last row, as at launch). */
  function setupDone() {
    setupSlot.replaceChildren();
    if (!gone && editor && typeof editor.focusLast === "function" && keyboardIsFree()) editor.focusLast();
  }

  const refreshNowCounts = debounce(async () => {
    try {
      const r = await get("/api/radar");
      if (!gone) renderCounts(r && r.counts);
    } catch {
      // keep the last counts
    }
  }, 250);

  function unmount() {
    gone = true;
    for (const off of offs) off();
    refreshNowCounts.cancel();
    coming.destroy();
    if (editor) {
      try {
        editor.destroy();
      } catch (err) {
        console.error("Editor destroy failed", err);
      }
    }
    if (state.currentEditor === editor) state.currentEditor = null;
  }

  renderDayState();
  renderSetup();
  renderSaveStatus(daySaveState(day));        // a closed editor of this day may still be saving
  coming.load();
  offs.push(on("today-changed", onTodayChanged), on("sources-changed", () => renderDayState()));
  offs.push(on("save-state", (s) => {
    if (s && s.date === day) renderSaveStatus(s);
  }));
  offs.push(on("settings-changed", ({ key } = {}) => {
    if (!key || key === "fiscal_year_start_month") fyEl.textContent = quarter();
  }));
  // Keyboard first (SPEC 13): a new user types their name first, then the note gets the keyboard (setupDone)
  const nameField = setupSlot.querySelector(".firstrun-name");
  if (nameField && keyboardIsFree()) nameField.focus();

  // -- note ------------------------------------------------------------------
  let data;
  try {
    data = await get(`/api/days/${day}`);
  } catch (err) {
    if (el.isConnected) {
      editorEl.replaceChildren(h(
        "div",
        { class: "day-error" },
        emptyState(loadProblem("This day", err)),
        h("button", { type: "button", class: "btn small", text: "Try again", onClick: () => navigate(`#/day/${day}`, { force: true }) }),
      ));
    }
    return { unmount };
  }
  if (!el.isConnected) return { unmount };   // the user moved on while the note loaded

  renderCounts(data.counts);
  try {
    editor = await createEditor(editorEl, { day, blocks: data.blocks || [], readOnly: false });
  } catch (err) {
    console.error("The editor failed to start", err);
    editorEl.replaceChildren(emptyState("The note could not open."));
    return { unmount };
  }
  if (!el.isConnected) return { unmount };
  state.currentEditor = editor;
  state.currentDay = day;
  offs.push(
    on("day-remote-changed", onRemoteChanged),
    on("radar-counts", ({ counts, isNow } = {}) => {
      if (isNow) {
        refreshNowCounts.cancel();
        renderCounts(counts);
      } else {
        refreshNowCounts();
      }
    }),
  );
  if (query && query.focus) focusSoon(query.focus, true);
  else if (keyboardIsFree() && typeof editor.focusLast === "function") {
    // Keyboard first (SPEC 13): at launch, on Today, Alt+Left/Right, or a picked date, typing goes to the note.
    editor.focusLast();
  }

  // -- events ----------------------------------------------------------------
  function focusSoon(id, cleanHash) {
    requestAnimationFrame(() => {
      if (gone || !editor) return;
      try {
        editor.focusBlock(id, { highlight: true });
      } catch (err) {
        console.error("Could not focus the block", err);
      }
      if (cleanHash && location.hash.startsWith(`#/day/${day}?`)) history.replaceState(null, "", `#/day/${day}`);
    });
  }

  /** Another part of the app changed this day on the server: save local edits, refetch, merge. */
  function onRemoteChanged(payload = {}) {
    if (payload.date !== day || !editor || gone) return;
    if (payload.focus) focusAfter = payload.focus;
    if (payload.closedEditor) fromClosedEditor = true;
    if (syncing) {
      again = true;
      return;
    }
    syncing = (async () => {
      do {
        again = false;
        try {
          await editor.flush();
        } catch {
          // unsaved text stays dirty in the editor; syncFromServer never touches dirty blocks
        }
        let fresh;
        try {
          fresh = await get(`/api/days/${day}`);
        } catch {
          break;
        }
        if (gone) return;
        // An empty today's template stays when the first entry comes from the radar or Coming up (SPEC 7.1),
        // not when it is text this window typed into an earlier editor of the day.
        editor.syncFromServer(fresh.blocks || [], { full: true, keepTemplate: !fromClosedEditor });
        renderCounts(fresh.counts);
      } while (again && !gone);
      if (focusAfter && !gone) {
        const id = focusAfter;
        focusAfter = null;
        focusSoon(id, false);
      }
    })().finally(() => {
      syncing = null;
    });
  }

  function onTodayChanged({ today, previous } = {}) {
    const typing = editor && typeof editor.isTyping === "function" && editor.isTyping();
    if (previous && today && day === previous && !typing) {
      navigate(`#/day/${today}`);
      return;
    }
    renderDayState();
    renderSetup();
  }

  /**
   * Save before the view changes. flush() resolves false when text is still unsaved; while the server
   * cannot be reached the day stays open, so that text remains on screen. Any other failure lets the
   * navigation go ahead: the editor keeps retrying in the background and shows a banner.
   */
  async function beforeLeave() {
    if (!editor || typeof editor.flush !== "function") return true;
    let saved = true;
    try {
      saved = await editor.flush();
    } catch (err) {
      if (!(err && err.name === "ApiError")) console.error("Editor flush failed", err);
      saved = err && err.name === "ApiError" && err.status === 0 ? "offline" : true;
    }
    if (saved === "offline" || (saved === false && editor.offline)) {
      toast("Your notes are not saved yet, so this day stays open. Start SAM Daybook, then try again.", { kind: "error" });
      return false;
    }
    return true;
  }

  return { beforeLeave, unmount };
}

// ---------------------------------------------------------------------------
// Coming up strip
// ---------------------------------------------------------------------------

function relativeDay(iso) {
  const n = daysBetween(state.today, iso);
  if (!Number.isFinite(n)) return "";
  if (n === 0) return "Today";
  if (n === 1) return "Tomorrow";
  if (n === -1) return "Yesterday";
  return n > 0 ? `In ${n}d` : `${-n}d ago`;
}

function comingUp() {
  let items = null;
  let failed = null;        // the error of the last load, while it failed
  let warnings = [];
  let asOf = null;
  let showAll = false;
  let seq = 0;
  const busy = new Set();

  const countEl = h("span", { class: "coming-count" });
  const pastEl = h("span", { class: "coming-past" });
  const asOfEl = h("span", { class: "coming-asof" });
  const toggle = h(
    "button",
    {
      type: "button",
      class: "coming-toggle",
      "aria-controls": "coming-body",
      onClick: () => saveSetting("coming_up_collapsed", !collapsed()),
    },
    icon("chevron-down", { cls: "coming-chevron" }),
    h("span", { class: "coming-heading", text: "Coming up" }),
  );
  const list = h("ul", { class: "coming-list" });
  const more = h("button", {
    type: "button",
    class: "btn small ghost coming-more",
    onClick: () => {
      showAll = !showAll;
      render();
    },
  });
  const warnEl = h("p", { class: "coming-warn" });
  // After the as-of, so the foot keeps its look while it is hidden (a renewal source is set up)
  const footLine = h("span", { class: "meta coming-foot-line", hidden: true, text: NO_RENEWAL_SOURCE });
  const body = h("div", { class: "coming-body", id: "coming-body" }, list, h("div", { class: "coming-foot" }, more, asOfEl, footLine), warnEl);
  const el = h("section", { class: "coming", "aria-label": "Coming up" }, h("div", { class: "coming-head" }, toggle, countEl, pastEl), body);

  const reload = debounce(() => load(), 300);
  const offs = [
    on("tasks-changed", () => reload()),
    on("today-changed", () => load()),
    on("categories-changed", () => render()),
    on("sources-changed", () => render()),
    on("settings-changed", ({ key } = {}) => {
      if (!key || key === "coming_up_collapsed") applyCollapsed();
    }),
  ];

  function collapsed() {
    return Boolean(state.settings.coming_up_collapsed);
  }

  /** A renewals tracker or a contract matrix is set up (state.sources), so the strip can hold renewal dates. */
  function renewalsSetUp() {
    return sourceSetUp("tracker") || sourceSetUp("matrix");
  }

  function applyCollapsed() {
    const c = collapsed();
    el.classList.toggle("is-collapsed", c);
    toggle.setAttribute("aria-expanded", c ? "false" : "true");
    toggle.title = c ? "Show coming up" : "Hide coming up";
    body.hidden = c;
  }

  async function load() {
    reload.cancel();
    const my = ++seq;
    try {
      const r = await get("/api/coming-up", { days: 60, past: 14 });
      if (my !== seq) return;
      // An item without a date (a notice-by cell that is not a date) never belongs here (contract 2).
      items = ((r && r.items) || []).filter((it) => it && it.date);
      warnings = (r && r.warnings) || [];
      asOf = (r && r.as_of) || null;
      failed = null;
    } catch (err) {
      if (my !== seq) return;
      failed = err || true;
    }
    render();
  }

  function render() {
    applyCollapsed();
    if (failed) {
      countEl.textContent = "";
      pastEl.textContent = "";
      list.replaceChildren(h(
        "li",
        { class: "coming-empty" },
        h("span", { text: loadProblem("Coming up", failed) }),
        " ",
        h("button", { type: "button", class: "btn small ghost coming-retry", text: "Try again", onClick: () => load() }),
      ));
      more.hidden = true;
      asOfEl.textContent = "";
      footLine.hidden = true;
      warnEl.hidden = true;
      return;
    }
    if (!items) return;
    // Neither renewal source set up: tasks only, the foot line says so, and no warnings or as-of from earlier paths
    const renewals = renewalsSetUp();
    const past = items.filter((it) => it.past_due).length;
    countEl.textContent = items.length ? String(items.length) : "";
    pastEl.textContent = past ? `${past} past due` : "";
    const shown = showAll ? items : items.slice(0, VISIBLE);
    const active = document.activeElement;
    const focusRow = active && list.contains(active) ? active.closest(".coming-row") : null;
    const focusKey = focusRow ? focusRow.dataset.key : null;
    const focusCls = focusRow ? active.className : null;
    list.replaceChildren(...(items.length
      ? shown.map(row)
      : [h("li", { class: "coming-empty", text: renewals ? "Nothing due in the next 60 days." : "No task due dates in the next 60 days." })]));
    if (focusKey) {
      const again = Array.from(list.querySelectorAll(".coming-row")).find((r) => r.dataset.key === focusKey);
      const target = again && Array.from(again.querySelectorAll("a, button")).find((b) => b.className === focusCls);
      (target || toggle).focus({ preventScroll: true });
    }
    more.hidden = items.length <= VISIBLE;
    more.textContent = showAll ? "Show fewer" : `Show ${items.length - VISIBLE} more`;
    more.setAttribute("aria-expanded", showAll ? "true" : "false");
    asOfEl.textContent = asOf && renewals
      ? `Dates as of ${asOf.slice(0, 10) === state.today ? fmt.time(asOf) : fmt.dateTime(asOf)}`
      : "";
    asOfEl.hidden = !renewals;
    footLine.hidden = renewals;
    const shownWarnings = renewals ? warnings : [];
    warnEl.hidden = !shownWarnings.length;
    warnEl.replaceChildren(...shownWarnings.map((w) => h("span", { class: "coming-warn-line" }, icon("triangle-alert", { size: 14 }), h("span", { text: String(w) }))));
  }

  function row(it) {
    const cats = (it.category_ids || []).map((id) => catById(id)).filter(Boolean);
    const titleIsName = cats.some((c) => nameKey(c.name) === nameKey(it.title));
    const what = h("span", { class: "coming-what" }, h("span", { class: "coming-label", text: it.label }));
    if (it.type === "task" && it.task_id) {
      what.append(h("a", { class: "coming-title", href: `#/task/${enc(it.task_id)}`, text: it.title || "Untitled task" }));
    } else if (it.title && !titleIsName) {
      what.append(h("span", { class: "coming-title", text: it.title }));
    }
    for (const c of cats) what.append(catChip(c));
    for (const f of it.flags || []) what.append(chip(f, { kind: "muted", cls: "coming-flag" }));
    const li = h(
      "li",
      { class: ["coming-row", it.past_due && "past-due", it.type === "task" && "is-task"], dataset: { key: it.key } },
      h("span", { class: "coming-date", text: fmt.dateShort(it.date), title: fmt.date(it.date) }),
      what,
      h("span", { class: "coming-rel", text: it.past_due ? `Past due, ${relativeDay(it.date).toLowerCase()}` : relativeDay(it.date) }),
    );
    if (it.type === "feed" && it.feed_key) {
      li.append(h("button", {
        type: "button",
        class: "btn small ghost coming-make",
        text: "Make task",
        "aria-label": `Make task: ${it.label}, ${it.title}`,
        title: "Add a task with this date to today's note",
        onClick: () => makeTask(it),
      }));
    } else {
      li.append(h("span", { class: "coming-make-space", "aria-hidden": "true" }));
    }
    return li;
  }

  async function makeTask(it) {
    if (busy.has(it.key)) return;
    busy.add(it.key);
    let block = null;
    try {
      block = await post("/api/feed/make-task", { key: it.feed_key });
    } catch (err) {
      if (!(err && err.name === "ApiError")) console.error("Make task failed", err);   // ApiError: api.js showed it
    } finally {
      busy.delete(it.key);
    }
    if (!block) return;
    const target = block.day || state.today;
    emit("day-remote-changed", { date: target });
    emit("tasks-changed");
    toast("Task added to today's note.", {
      kind: "success",
      actions: [{ label: "Show", onClick: () => showBlock(target, block.id) }],
    });
  }

  function destroy() {
    for (const off of offs) off();
    reload.cancel();
    seq += 1;
  }

  applyCollapsed();
  return { el, load, destroy };
}
