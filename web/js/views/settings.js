// views/settings.js: Settings (#/settings), SPEC 7.7.
//
// Paths (with Save; under each path the state of the saved path, from "sources" in GET /api/settings and in
// each save's answer, and Clear, which saves the blank path at once; under the folder Claude reads, the switch for
// private lines there, saved at once), vendor folder rescan and hidden
// folders, the categories table (inline name and alias edits, sync, color, pin, hide), vendor sync mode
// (Live, Dry run, Off) with the Planned writes preview and a "Turn on live sync" button that explains itself first
// (one line instead while no Vendors folder is set up, state.sources),
// renewal dates feed (sources, refresh interval, done statuses, Refresh now with as-of and
// warnings), look (a list of the looks, saved when picked; main.js draws it at once), theme, the month the fiscal year
// starts in (saved when picked), the organization People names the internal
// side with, ServiceNow base URL, day template, port (restart note), Start at login (a sentence in
// place of the switch while the app runs from a removable drive, app_on_removable_drive in GET /api/settings),
// the last daily backup (from GET /api/settings), folders (data, logs, backups, mirror),
// Recently deleted with Restore, and Quit.

import { h, fmt, plural } from "../util.js";
import { icon, iconButton, dot, popover, toast, emptyState } from "../ui.js";
import {
  state, on, emit, saveSettings, setSources, refreshCategories, refreshSync, sourceSetUp, LOOKS, lookName,
} from "../state.js";
import { get, post, patch } from "../api.js";
import { quitApp } from "../nav.js";
import {
  button, badge, switchControl, copyWithToast, errorLine, fileName, stamp, jumpTo, remapDialog, loadFailure, pageHeader,
  setBusy, isBusy,
} from "./record.js";

// The jump buttons at the top, one per section
const SECTIONS = [
  ["set-paths", "Paths"],
  ["set-folders", "Vendor folders"],
  ["set-categories", "Categories"],
  ["set-sync", "Vendor sync"],
  ["set-feed", "Renewal dates"],
  ["set-look", "Appearance"],
  ["set-app", "App"],
  ["set-deleted", "Recently deleted"],
];

const COLOR_NAMES = ["Blue", "Green", "Amber", "Rose", "Violet", "Cyan", "Orange", "Lime", "Fuchsia", "Slate"];

const MODE_HELP = {
  live: "Live: each vendor's notes file is updated about 10 seconds after a change.",
  dry_run: "Dry run: nothing is written. Planned writes shows what live sync would do.",
  off: "Off: no vendor files are written. Files already there stay as they are.",
};

const ACTIONS = {
  create: ["Create", "accent"],
  update: ["Update", null],
  pause: ["Paused", "warn"],
  skip: ["Skip", null],
};

// Start at login while the app runs from a removable drive: its Startup shortcut would point at the drive, so the
// server refuses it and the switch gives way to this sentence
const LOGIN_ON_THE_DRIVE = "Not available while SAM Daybook runs from a removable drive.";
const LOGIN_HELP = "Starts SAM Daybook when you sign in to Windows.";

// Vendor sync without a Vendors folder: the section is its heading and this one line
const NO_VENDORS_FOLDER = "Set a Vendors folder in Paths to use vendor notes files.";
// With one: what it does, and the shared Vendors folder line
const SYNC_DESC = "Keeps one notes file in each vendor folder, so your notes sit beside the vendor's contracts. Pause, "
  + "overwrite, or stop a vendor on its page.";
const SHARED_FOLDER = "If a colleague's SAM Daybook uses the same Vendors folder, only one of you should turn on live "
  + "sync. Otherwise each app sees the other's changes as outside edits and pauses that vendor.";

const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });

function formatBytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return plural(v, "byte");
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / (1024 * 1024)).toFixed(1)} MB`;
}

function toText(v) {
  return v == null ? "" : String(v);
}

// The state of a saved path (sources.source_states) in Settings, Paths: [text, icon]
const PATH_STATES = {
  not_set_up: ["Not set", "circle"],
  found: ["Found", "circle-check"],
  will_be_created: ["Will be created", "info"],
  not_found: ["Not found", "triangle-alert"],
  not_reachable: ["Not reachable (no answer within 1 s)", "triangle-alert"],
};

// Settings, Paths. source: the sources.NAMES entry for the path; name: the path in a sentence.
const PATH_FIELDS = [
  {
    key: "mirror_root", source: "mirror", name: "the folder Claude reads", label: "Folder Claude reads (optional)",
    help: "Plain-text copies of your notes and recaps, kept up to date. Point Claude at this folder. The app works fully without it.",
  },
  {
    key: "vendors_root", source: "vendors", name: "the Vendors folder", label: "Vendors folder (optional)",
    help: "A folder with one subfolder per vendor, like Vendors\\Quillstream. Changing it puts vendor notes files in Dry run.",
  },
  {
    key: "tracker_path", source: "tracker", name: "the renewals tracker", label: "Renewals tracker (optional)",
    help: "An Excel renewals sheet. The app reads a copy and never changes the file.",
  },
  {
    key: "matrix_path", source: "matrix", name: "the contract matrix", label: "Contract matrix (optional)",
    help: "An Excel workbook with Deadlines and Contacts sheets. Read only.",
  },
  {
    key: "people_seed_path", source: "people_seed", name: "the people file", label: "People file (optional)",
    help: "A Markdown file with a people table, read once. Most people leave this empty and add people as they go.",
  },
].map((f) => ({ ...f, mono: true }));

// The switch under the folder Claude reads: private lines are copied there unless it is off, and its
// help says what happens either way. Help and the files name it by this label (help_text.PRIVATE_SWITCH).
const PRIVATE_LABEL = "Private lines for Claude";
const PRIVATE_HELP = "On: private lines are copied to the folder Claude reads too, marked (private). Off: they are "
  + "left out, but the daily backups there still hold every line. Recaps you saved with Include private keep them.";

// Appearance and notes: the month the fiscal year starts in (the quarter on each day,
// dates.fy_quarter) and the organization People shows for the internal side (people.side_label)
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
// Look: Classic or one of the looks of css/looks.css; Theme picks its day or night version
const LOOK_LABEL = "Look";
const LOOK_HELP = "Colors and type for the whole app. Each look has a light and a dark version; Theme picks which.";
const FISCAL_LABEL = "Fiscal year starts in";
const FISCAL_HELP = "Sets the fiscal year and quarter shown on each day, like FY27 Q2.";
const ORGANIZATION_HELP = "Your own colleagues show under this name on People. Leave it empty to show Internal.";
const MAX_NAME = 120;   // app.MAX_NAME: Your name and Organization, spaces tidied
// What Python's str.split() splits on (str.isspace), so a name is tidied here as text.collapse_ws tidies it there
const PY_SPACES = /[\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/;

/** The saved start month, 1 to 12; anything else reads as January, as on the server (dates.fy_start_month). */
function fiscalMonth(value) {
  return Number.isInteger(value) && value >= 1 && value <= 12 ? value : 1;
}

/**
 * The organization's problem in app.clean_setting's words (no period, as Your name's and the ServiceNow field's
 * errors end), or null. Counted as the server counts: once its spaces are tidied, by character (code point), not
 * UTF-16 unit, so an emoji is one.
 */
function organizationProblem(value) {
  const text = String(value || "").split(PY_SPACES).filter(Boolean).join(" ");
  if ([...text].length > MAX_NAME) return `Organization can be at most ${MAX_NAME} characters`;
  if (["vendor", "reseller"].includes(text.toLowerCase())) return "Organization cannot be Vendor or Reseller";
  return null;
}

/** Your name's help, built from the field: how the files the app writes name the user (render_md.generated_by). */
function nameHelp(value) {
  const name = String(value || "").trim().split(/\s+/).join(" ");
  return `Goes in the files the app writes, as in "from ${name ? `${name}'s ` : ""}daily notes".`;
}

/** Add id to el's aria-describedby, once, after the ids already there. */
function describeBy(el, id) {
  const ids = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
  if (!ids.includes(id)) el.setAttribute("aria-describedby", [...ids, id].join(" "));
}

let errorSeq = 0;   // ids for the error line of each group of fields

export async function mount(el) {
  const page = h("div", { class: "page wide set" });
  el.append(page);
  let alive = true;
  const subs = [];

  // Planned writes renders every vendor's notes file on the server, which takes seconds on a big profile:
  // the page draws without it, and its own slot shows "Loading planned writes." until it arrives (H1).
  const [settingsR, , , feedR, deletedR] = await Promise.allSettled([
    get("/api/settings"),
    refreshCategories(),
    refreshSync(),
    get("/api/feed/status"),
    get("/api/deleted"),
  ]);
  if (settingsR.status === "rejected") {
    page.append(loadFailure(settingsR.reason, "page", null));
    return {};
  }
  const info = settingsR.value || {};
  const S = { ...state.settings, ...(info.settings || {}) };
  const profile = info.profile || {};
  let restartRequired = info.restart_required || [];
  // The daily backup's status, read now: the window's bootstrap can be older than the startup backup, and
  // Today's stale banner follows what Settings read.
  if (info.backup) state.backup = info.backup;
  const backup = state.backup;
  // The state of each path, read now too: a path that was missing at launch may be found since (Today follows)
  if (info.sources) setSources(info.sources);

  // -- shared pieces ----------------------------------------------------------

  function section(id, title, desc, ...content) {
    return h(
      "section",
      { class: "section set-section", id, "aria-labelledby": `${id}-title` },
      h("h2", { class: "set-title", id: `${id}-title`, tabindex: "-1", text: title }),
      desc ? h("p", { class: "set-desc", text: desc }) : null,
      ...content,
    );
  }

  /** A label and its control. The help under a field's label (forId) is the field's description too, so a screen
   *  reader reads it with the label (fieldGroup adds its error line). */
  function settingRow(label, help, control, forId) {
    const helpId = forId && help ? `${forId}-help` : null;
    const row = h(
      "div",
      { class: "set-row" },
      h(
        "div",
        { class: "set-label" },
        forId ? h("label", { htmlFor: forId, text: label }) : h("span", { class: "set-label-text", text: label }),
        help ? h("p", { class: "set-help", id: helpId, text: help }) : null,
      ),
      h("div", { class: "set-control" }, control),
    );
    const field = helpId ? row.querySelector(`#${CSS.escape(forId)}`) : null;
    if (field) describeBy(field, helpId);
    return row;
  }

  const groups = [];   // every fieldGroup's sync(), so a setting changed elsewhere on the page shows in its field

  /**
   * Text fields saved together with one Save button (enabled while something changed). Save sends only the
   * fields the user edited; a field the user did not touch follows the setting (see sync), so a value set
   * elsewhere (Use this file) is never sent back stale.
   * A field's help may be a function of its value: it follows the typing. A field with a source (a path) also
   * shows the state of its saved path under it (state.sources), hidden while the field holds an unsaved edit,
   * and a Clear button while a path is saved: Clear saves the blank path at once, and its toast's Undo saves
   * the path again. onSaved(body, answer, actions) shows the toast, with actions (Clear's Undo), and does what a
   * saved key needs. Each field's description is its help, then the group's error line; the field the error is
   * about has aria-invalid while the line shows. f.autocomplete names what the browser may fill in (default off).
   * f.below() makes a row that goes right under the field's own (it saves on its own, like a switch).
   */
  function fieldGroup(fields, onSaved) {
    const inputs = new Map();
    const helps = new Map();    // key -> the help line of a field whose help follows its value
    const paths = new Map();    // key -> {status, clear} of a path field
    const edited = new Set();   // keys the user typed in since they last matched the setting
    const err = errorLine();
    err.el.id = `set-error-${(errorSeq += 1)}`;
    const rows = fields.map((f) => {
      const id = `set-${f.key}`;
      const input = h(f.type === "textarea" ? "textarea" : "input", {
        id,
        class: ["input", "set-input", f.mono && "mono", f.short && "is-short"],
        type: f.type === "textarea" ? null : f.type || "text",
        rows: f.type === "textarea" ? "4" : null,
        min: f.min ?? null,
        max: f.max ?? null,
        placeholder: f.placeholder || null,
        value: toText(S[f.key]),
        spellcheck: f.spell ? "true" : "false",
        autocomplete: f.autocomplete || "off",
      });
      inputs.set(f.key, input);
      let control = input;
      if (f.source) {
        const status = h("p", { class: "set-path-status", hidden: true });
        const clear = button("Clear", () => clearPath(f), { cls: "set-path-clear" });
        clear.setAttribute("aria-label", `Clear ${f.name}`);
        paths.set(f.key, { status, clear });
        control = h("div", { class: "set-path" }, h("div", { class: "set-path-line" }, input, clear), status);
      }
      const follows = typeof f.help === "function";
      const row = settingRow(f.label, follows ? f.help(input.value) : f.help, control, id);
      if (follows) helps.set(f.key, row.querySelector(".set-help"));
      describeBy(input, err.el.id);
      return f.below ? [row, f.below()] : row;
    });
    const save = button("Save", () => doSave(), { primary: true });
    const revert = button("Revert", () => doRevert(), { ghost: true });
    setBusy(save, true);
    setBusy(revert, true);

    const valueOf = (f) => {
      const raw = inputs.get(f.key).value;
      return f.type === "textarea" ? raw : raw.trim();
    };
    function changes() {
      const out = {};
      for (const f of fields) {
        if (!edited.has(f.key)) continue;
        const text = valueOf(f);
        if (text !== toText(S[f.key])) out[f.key] = text;
      }
      return out;
    }
    /** A help that follows the field, and a path's Clear button and state line (about the saved path only). */
    function paintField(f) {
      const help = helps.get(f.key);
      if (help) help.textContent = f.help(inputs.get(f.key).value);
      const p = paths.get(f.key);
      if (!p) return;
      const saved = toText(S[f.key]).trim();
      const src = state.sources && state.sources[f.source];
      p.clear.hidden = !saved;
      const known = src && PATH_STATES[src.state] && toText(src.path).trim() === saved;
      p.status.hidden = !known || valueOf(f) !== toText(S[f.key]);
      if (!known) return;
      const [text, glyph] = PATH_STATES[src.state];
      const line = src.state === "found" && src.last_written_at ? `Found. Last copy ${fmt.dateTime(src.last_written_at)}.` : text;
      p.status.dataset.state = src.state;
      p.status.replaceChildren(icon(glyph, { size: 14 }), h("span", { class: "set-path-text", text: line }));
    }
    /** The group's error line, and aria-invalid on the field it is about (key); an empty text clears both. */
    function showError(text, key = null) {
      err.show(text);
      for (const [k, input] of inputs) {
        if (text && k === key) input.setAttribute("aria-invalid", "true");
        else input.removeAttribute("aria-invalid");
      }
    }
    function refresh() {
      const dirty = Object.keys(changes()).length > 0;
      setBusy(save, !dirty);
      setBusy(revert, !dirty);
      if (!dirty) showError("");
      for (const f of fields) paintField(f);
    }
    /** Fields the user has not edited show the current setting. */
    function sync() {
      for (const f of fields) {
        if (!edited.has(f.key)) inputs.get(f.key).value = toText(S[f.key]);
      }
      refresh();
    }
    groups.push(sync);
    function doRevert() {
      edited.clear();
      sync();
    }
    async function doSave() {
      const diff = changes();
      const body = {};
      const sent = {};
      for (const f of fields) {
        if (!(f.key in diff)) continue;
        const problem = f.validate ? f.validate(diff[f.key]) : null;
        if (problem) {
          showError(problem, f.key);
          inputs.get(f.key).focus();
          return;
        }
        body[f.key] = f.parse ? f.parse(diff[f.key]) : diff[f.key];
        sent[f.key] = inputs.get(f.key).value;
      }
      if (!Object.keys(body).length) return;
      setBusy(save, true);
      const r = await saveSettings(body);
      if (!alive) return;
      if (!r) {
        refresh();
        return;
      }
      afterSave(body, sent, r, []);
    }
    function afterSave(body, sent, r, actions) {
      Object.assign(S, body, r.settings || {});
      // A saved field shows the stored value, unless the user typed in it again while the save ran.
      for (const key of Object.keys(sent)) {
        if (inputs.get(key).value === sent[key]) edited.delete(key);
      }
      for (const g of groups) g();
      if (Array.isArray(r.restart_required)) restartRequired = r.restart_required;
      if (onSaved) onSaved(body, r, actions);
      else toast("Saved.", { kind: "success", actions });
    }
    /** Save one path as given (Clear, Undo); the field then shows the stored path, whatever was typed in it. */
    async function savePath(f, value, actions) {
      const r = await saveSettings({ [f.key]: value });
      if (!alive || !r) return;
      edited.delete(f.key);
      afterSave({ [f.key]: value }, {}, r, actions);
    }
    function clearPath(f) {
      const before = toText(S[f.key]);
      const undo = () => (alive ? savePath(f, before, []) : saveSettings({ [f.key]: before }));
      return savePath(f, "", [{ label: "Undo", onClick: undo }]);
    }
    for (const [key, input] of inputs) {
      input.addEventListener("input", () => {
        edited.add(key);
        refresh();
      });
      if (input.tagName === "INPUT") {
        input.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            if (!isBusy(save)) doSave();
          }
        });
      }
    }
    for (const f of fields) paintField(f);
    return h("div", { class: "set-group" }, rows, err.el, h("div", { class: "set-group-actions" }, revert, save));
  }

  /** A setting that is a list of short strings (chips with remove buttons plus an Add field). */
  function listSetting(key, label, help, placeholder) {
    const id = `set-${key}`;
    const tags = h("ul", { class: "set-tags", "aria-label": label });
    const input = h("input", { class: "input set-list-input", id, placeholder, autocomplete: "off", spellcheck: "false" });
    const add = button("Add", () => addValue(), { icon: "plus" });
    const values = () => (Array.isArray(S[key]) ? S[key].slice() : []);
    function paint() {
      const list = values();
      tags.replaceChildren(...list.map((v) => h(
        "li",
        { class: "set-tag" },
        h("span", { text: v }),
        iconButton("x", `Remove ${v}`, () => removeValue(v), { small: true }),
      )));
      if (!list.length) tags.append(h("li", { class: "set-tags-empty muted", text: "None" }));
    }
    async function store(next) {
      const r = await saveSettings({ [key]: next });
      if (r) S[key] = r.settings && key in r.settings ? r.settings[key] : next;
      paint();
      return Boolean(r);
    }
    async function addValue() {
      const v = input.value.trim();
      if (!v) return;
      input.value = "";   // cleared at once; restored below if the save fails and nothing new was typed
      if (values().some((x) => x.toLowerCase() === v.toLowerCase())) return;
      if (!(await store([...values(), v])) && !input.value) input.value = v;
      input.focus();
    }
    async function removeValue(v) {
      await store(values().filter((x) => x !== v));
      input.focus();
    }
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addValue();
      }
    });
    paint();
    return settingRow(label, help, h("div", { class: "set-list" }, tags, h("div", { class: "set-list-add" }, input, add)), id);
  }

  /** A boolean setting saved at once with a switch. */
  function toggleRow(key, label, help, after) {
    const id = `set-${key}`;
    const sw = switchControl(null, Boolean(S[key]), async (value) => {
      const r = await saveSettings({ [key]: value });
      if (!r) return false;
      S[key] = value;
      if (after) after(value);
      return true;
    }, { id });
    return settingRow(label, help, sw, id);
  }

  /** Buttons with aria-pressed in a group (theme, sync mode). paint() updates them in place, so focus stays. */
  function segmented(label, options, current, onPick) {
    const buttons = options.map(([v, text]) => h("button", {
      type: "button",
      class: "tab",
      dataset: { value: v },
      text,
      onClick: () => onPick(v),
    }));
    const group = h("div", { class: "tabs set-seg", role: "group", "aria-label": label }, buttons);
    function paint(value) {
      for (const b of buttons) {
        const on = b.dataset.value === value;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      }
    }
    paint(current);
    return { el: group, paint };
  }

  function fact(label, value, opts = {}) {
    let open = null;
    if (opts.open) {
      open = button(opts.open[0], () => openFolder(opts.open[1]), { ghost: true, icon: "folder" });
      open.setAttribute("aria-label", `Open ${label.toLowerCase()}`);
    }
    return h(
      "div",
      { class: "set-fact" },
      h("dt", { text: label }),
      h(
        "dd",
        {},
        h("span", { class: opts.mono ? "mono set-fact-value" : "set-fact-value", text: value || "Not set", title: value || null }),
        value && opts.copy ? iconButton("copy", `Copy ${label.toLowerCase()} path`, () => copyWithToast(value, "Path copied."), { small: true }) : null,
        open,
      ),
    );
  }

  async function openFolder(target) {
    try {
      await post("/api/open", { target });
    } catch {
      // api.js showed why
    }
  }

  // -- Paths ------------------------------------------------------------------

  function pathsSection() {
    const privateRow = () => toggleRow("claude_include_private", PRIVATE_LABEL, PRIVATE_HELP);
    const group = fieldGroup([
      ...PATH_FIELDS.map((f) => (f.key === "mirror_root" ? { ...f, below: privateRow } : f)),
      { key: "user_name", label: "Your name", help: nameHelp, placeholder: "Your name", spell: true, autocomplete: "name" },
    ], async (body, r, actions) => {
      if ("vendors_root" in body) {
        // A cleared folder leaves nothing to sync (the Vendor sync section is one line), so Dry run goes unsaid
        const text = body.vendors_root ? "Saved. Sync is now Dry run for the new Vendors folder." : "Saved.";
        toast(text, { kind: "success", actions });
        await Promise.allSettled([refreshSync(), refreshCategories()]);
        if (alive) {
          S.sync_mode = (state.sync && state.sync.mode) || "dry_run";
          sync.repaint();
          sync.loadPlanned();
        }
      } else {
        toast("Saved.", { kind: "success", actions });
      }
    });
    subs.push(on("sources-changed", () => {
      if (alive) for (const g of groups) g();
    }));
    return section(
      "set-paths",
      "Paths",
      "Where the app looks for optional files. Leave a path empty if you do not use it.",
      h(
        "dl",
        { class: "set-facts" },
        fact("Data folder", profile.data_dir, { mono: true, copy: true, open: ["Open", "data"] }),
        fact("Database", profile.db_path, { mono: true, copy: true }),
        fact("Logs folder", profile.logs_dir, { mono: true, copy: true, open: ["Open", "logs"] }),
        fact("App folder", profile.app_dir, { mono: true, copy: true }),
      ),
      group,
    );
  }

  // -- Vendor folders -----------------------------------------------------------

  function foldersSection() {
    const result = h("p", { class: "set-result meta", "aria-live": "polite" });
    const rescan = button("Rescan vendor folders", async () => {
      setBusy(rescan, true);
      let r;
      try {
        r = await post("/api/categories/rescan", {});
      } catch {
        setBusy(rescan, false);
        return;
      }
      setBusy(rescan, false);
      if (!alive) return;
      const known = ["added", "converted", "restored", "missing", "skipped"].some((k) => r && Array.isArray(r[k]));
      if (!known) {
        // Ran as a background job: the categories refresh when it finishes.
        result.textContent = "Rescan started. Your vendors and topics update when it finishes.";
        setTimeout(() => {
          if (alive) refreshCategories().catch(() => {});
        }, 2000);
        return;
      }
      // The Vendors folder itself could not be listed: the server's sentence says why and what to do, and nothing
      // finished, so there is no success toast
      const root = String(S.vendors_root || "").trim();
      const noFolder = (r.skipped || []).find((s) => s && s.reason && root && s.folder === root);
      if (noFolder) {
        result.textContent = noFolder.reason;
        return;
      }
      const parts = [];
      if (r.added && r.added.length) parts.push(`Added ${r.added.join(", ")}.`);
      if (r.converted && r.converted.length) parts.push(`Now vendors: ${r.converted.join(", ")}.`);
      if (r.restored && r.restored.length) parts.push(`Found again: ${r.restored.join(", ")}.`);
      if (r.missing && r.missing.length) parts.push(`Missing: ${r.missing.join(", ")}.`);
      if (r.skipped && r.skipped.length) parts.push(`Skipped: ${r.skipped.map((s) => (s.reason ? `${s.folder} (${s.reason})` : s.folder)).join(", ")}.`);
      result.textContent = parts.length ? parts.join(" ") : "No changes.";
      toast(`Rescan finished: ${(r.added || []).length} added, ${(r.missing || []).length} missing.`, { kind: "success" });
      refreshCategories().catch(() => {});
      refreshSync().catch(() => {});
      sync.loadPlanned();
    }, { icon: "refresh-cw" });
    return section(
      "set-folders",
      "Vendor folders",
      "Each folder directly under the Vendors folder becomes a vendor. Rescan lists folders only; nothing on disk changes.",
      settingRow("Rescan", "Runs at startup too. Folders whose names start with an underscore or a period are always skipped.", h("div", { class: "set-inline" }, rescan, result)),
      listSetting("hidden_folders", "Hidden folders", "Folder names that Rescan skips.", "Folder name"),
    );
  }

  // -- Categories -------------------------------------------------------------

  function categoriesSection() {
    const filter = h("input", { class: "input set-cat-filter", type: "search", placeholder: "Filter categories", "aria-label": "Filter categories", autocomplete: "off" });
    const count = h("span", { class: "meta" });
    const tbody = h("tbody");
    const table = h(
      "table",
      { class: "table set-cats" },
      h("thead", {}, h("tr", {}, ["Name", "Kind", "Aliases", "Folder and notes file", "Sync", "Color", "Pin", "Hide"].map((t) => h("th", { scope: "col", text: t })))),
      tbody,
    );
    let stale = false;

    function paint() {
      const q = filter.value.trim().toLowerCase();
      const all = state.categories.slice().sort((a, b) => (a.kind === b.kind ? byName(a, b) : a.kind === "vendor" ? -1 : 1));
      const shown = all.filter((c) => !q || [c.name, ...(c.aliases || []), c.folder_name || ""].some((s) => String(s).toLowerCase().includes(q)));
      count.textContent = q ? `${shown.length} of ${plural(all.length, "category", "categories")}` : plural(all.length, "category", "categories");
      tbody.replaceChildren(...shown.map(catRow));
      if (!shown.length) tbody.append(h("tr", {}, h("td", { colspan: "8" }, emptyState(q ? `No vendors or topics match "${filter.value.trim()}".` : "No vendors or topics yet."))));
    }

    async function patchCat(c, body, message) {
      let updated;
      try {
        updated = await patch(`/api/categories/${c.id}`, body);
      } catch {
        return false;
      }
      Object.assign(c, updated);
      refreshCategories().catch(() => {});
      if ("sync_enabled" in body || "name" in body) refreshSync().catch(() => {});
      if (message) toast(message, { kind: "success" });
      return true;
    }

    function inlineEdit(input, current, commit) {
      let busy = false;
      async function go() {
        const v = input.value.trim();
        if (busy) return;
        if (v === current()) {
          input.value = current();
          return;
        }
        busy = true;
        await commit(v);
        busy = false;
        input.value = current();
      }
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          go();
        } else if (e.key === "Escape" && input.value !== current()) {
          e.preventDefault();
          input.value = current();
        }
      });
      input.addEventListener("blur", () => go());
    }

    function cellCheck(checked, label, onChange) {
      const box = h("input", { type: "checkbox", checked, "aria-label": label });
      let busy = false;
      box.addEventListener("change", async () => {
        if (busy) {
          box.checked = !box.checked;
          return;
        }
        const wanted = box.checked;
        busy = true;
        const ok = await onChange(wanted);
        busy = false;
        if (!ok) box.checked = !wanted;
      });
      return box;
    }

    function colorButton(c) {
      const btn = h("button", { type: "button", class: "set-color", "aria-haspopup": "dialog" });
      const paintBtn = () => {
        const i = Number(c.color) || 0;
        btn.replaceChildren(h("span", { class: `cat-dot cat-${i}`, "aria-hidden": "true" }));
        btn.setAttribute("aria-label", `Color for ${c.name}: ${COLOR_NAMES[i]}`);
        btn.title = COLOR_NAMES[i];
      };
      paintBtn();
      btn.addEventListener("click", () => {
        const now = Number(c.color) || 0;
        const grid = h("div", { class: "set-swatches", role: "group", "aria-label": `Color for ${c.name}` }, COLOR_NAMES.map((name, i) => h(
          "button",
          {
            type: "button",
            class: ["set-swatch", `cat-${i}`, i === now && "is-current"],
            "aria-pressed": i === now ? "true" : "false",
            "aria-label": name,
            title: name,
            onClick: async () => {
              pop.close();
              if (i !== now && (await patchCat(c, { color: i }))) paintBtn();
            },
          },
          h("span", { class: "cat-dot", "aria-hidden": "true" }),
        )));
        const pop = popover(btn, grid, { placement: "bottom-end", className: "set-swatch-pop", label: `Color for ${c.name}` });
      });
      return btn;
    }

    /** A notes file name with a line-break chance after each underscore, where a narrow column wraps it (pages.css). */
    function wrappable(name) {
      return String(name).split(/(?<=_)/).flatMap((part, i) => (i ? [h("wbr"), part] : [part]));
    }

    function folderCell(c) {
      if (!c.folder_path) return h("span", { class: "muted", text: c.kind === "vendor" ? "No folder" : "None" });
      return h(
        "div",
        { class: "set-folder" },
        h("span", { class: "set-folder-name", text: c.folder_name || fileName(c.folder_path), title: c.folder_path }),
        h("span", { class: ["set-notes-file", c.notes_filename ? "mono" : "muted"] },
          c.notes_filename ? wrappable(c.notes_filename) : "No notes file yet"),
        c.folder_missing
          ? h("span", { class: "set-missing" }, badge("Folder missing", "danger"), button("Remap", () => remapDialog(c), { ghost: true }))
          : null,
      );
    }

    /** Kind: a topic can become a vendor; the server keeps a vendor with a folder a vendor and says why. */
    function kindSelect(c) {
      const sel = h("select", { class: "select set-cell", value: c.kind },
        h("option", { value: "vendor", text: "Vendor" }), h("option", { value: "topic", text: "Topic" }));
      let busy = false;
      sel.addEventListener("change", async () => {
        if (busy) {
          sel.value = c.kind;
          return;
        }
        const wanted = sel.value;
        busy = true;
        await patchCat(c, { kind: wanted }, `${c.name} is now a ${wanted}.`);
        busy = false;
        sel.value = c.kind;                  // the saved kind, or the old one when the server refused
      });
      return sel;
    }

    function catRow(c) {
      const name = h("input", { class: "input set-cell", value: c.name, spellcheck: "false", maxlength: "120" });
      const kind = kindSelect(c);
      const aliases = h("input", { class: "input set-cell set-aliases", value: (c.aliases || []).join(", "), placeholder: "None", spellcheck: "false" });
      const syncBox = c.kind === "vendor" && c.folder_path
        ? cellCheck(Boolean(c.sync_enabled), "", (v) => patchCat(c, { sync_enabled: v }))
        : null;
      const color = colorButton(c);
      const pin = cellCheck(Boolean(c.pinned), "", (v) => patchCat(c, { pinned: v }));
      const hide = cellCheck(Boolean(c.hidden), "", (v) => patchCat(c, { hidden: v }));
      // Labels name the category; a rename updates them at once (the row redraws when focus leaves the table).
      const label = () => {
        name.setAttribute("aria-label", `Name of ${c.name}`);
        kind.setAttribute("aria-label", `Kind of ${c.name}`);
        aliases.setAttribute("aria-label", `Aliases of ${c.name}, separated by commas`);
        if (syncBox) syncBox.setAttribute("aria-label", `Sync notes file for ${c.name}`);
        color.setAttribute("aria-label", `Color for ${c.name}: ${COLOR_NAMES[Number(c.color) || 0]}`);
        pin.setAttribute("aria-label", `Pin ${c.name} to the sidebar`);
        hide.setAttribute("aria-label", `Hide ${c.name} from the Library`);
      };
      label();
      inlineEdit(name, () => c.name, async (v) => {
        if (!v || /[\[\]]/.test(v)) {
          toast("Names need 1 to 120 characters and no square brackets.", { kind: "error" });
          return false;
        }
        const ok = await patchCat(c, { name: v }, `Renamed to ${v}. Tags in your notes now use the new name.`);
        if (ok) label();
        return ok;
      });
      inlineEdit(aliases, () => (c.aliases || []).join(", "), (v) => patchCat(c, {
        aliases: v.split(/[,;]/).map((s) => s.trim()).filter(Boolean),
      }, "Aliases saved."));
      return h(
        "tr",
        { class: ["set-cat-row", c.hidden && "is-hidden"], dataset: { categoryId: c.id } },
        h("td", { class: "set-cat-name" }, name),
        h("td", {}, kind),
        h("td", {}, aliases),
        h("td", {}, folderCell(c)),
        h("td", { class: "set-center" }, syncBox || h("span", { class: "muted", title: "Only vendors with a folder sync", text: "None" })),
        h("td", { class: "set-center" }, color),
        h("td", { class: "set-center" }, pin),
        h("td", { class: "set-center" }, hide),
      );
    }

    filter.addEventListener("input", paint);
    subs.push(on("categories-changed", () => {
      if (table.contains(document.activeElement)) stale = true;
      else paint();
    }));
    table.addEventListener("focusout", (e) => {
      if (stale && !table.contains(e.relatedTarget)) {
        stale = false;
        setTimeout(() => {
          if (alive && !table.contains(document.activeElement)) paint();
          else stale = true;
        }, 0);
      }
    });
    paint();
    return section(
      "set-categories",
      "Categories",
      "Your vendors and topics. Names and aliases are unique, ignoring case. Renaming rewrites the tag in every note. "
        + "Edits save when you press Enter or leave the field.",
      h("div", { class: "toolbar" }, filter, count),
      h("div", { class: "set-table-wrap" }, table),
    );
  }

  // -- Vendor sync -----------------------------------------------------------------

  const sync = (() => {
    let planned = null;
    let plannedError = null;
    const modeHelp = h("p", { class: "set-help set-mode-help" });
    const liveSlot = h("div", { class: "set-live" });
    const plannedSlot = h("div", { class: "set-planned" });
    const mode = () => (state.sync && state.sync.mode) || S.sync_mode || "dry_run";
    const seg = segmented("Sync mode", [["live", "Live"], ["dry_run", "Dry run"], ["off", "Off"]], mode(), (v) => choose(v));

    function repaint() {
      const m = mode();
      seg.paint(m);
      modeHelp.textContent = MODE_HELP[m] || "";
      liveSlot.replaceChildren(m === "live"
        ? h("p", { class: "set-live-on" }, dot("ok"), h("span", { text: "Live sync is on." }))
        : explainLive());
    }

    /** What live sync does, shown before the one-click switch (SPEC 8.2: one click turns it on). */
    function explainLive() {
      const items = planned && Array.isArray(planned.items) ? planned.items : [];
      const writes = items.filter((i) => i.action === "create" || i.action === "update").length;
      const paused = items.filter((i) => i.action === "pause").length;
      return h(
        "div",
        { class: "set-explain" },
        h("p", { text: "Live sync keeps one notes file current in each vendor folder, named like Quillstream_Notes.md, so you and Claude can read your notes beside the contracts." }),
        h(
          "ul",
          {},
          h("li", { text: "It writes only that file, in place, about 10 seconds after a change." }),
          h("li", { text: "It never creates folders and never renames, moves, or deletes anything." }),
          h("li", { text: "Private lines never reach these files." }),
          h("li", { text: "If a notes file is edited outside the app, that vendor pauses until you choose what to do." }),
        ),
        h("p", { class: "set-explain-count", text: items.length
          ? `Right now that means ${plural(writes, "file")} to write${paused ? `, and ${paused} paused` : ""}. Planned writes below lists each one.`
          : "Planned writes below lists each file it would write." }),
        h("div", { class: "set-live-cta" }, button("Turn on live sync", () => choose("live"), { primary: true, small: false, icon: "refresh-cw" })),
      );
    }

    const refresh = iconButton("refresh-cw", "Refresh planned writes", () => loadPlanned(), { small: true });

    /** Where a notes file goes: its path under the Vendors folder (Quillstream\Quillstream_Notes.md), else in full. */
    function shownPath(path) {
      const p = String(path || "");
      const root = String(S.vendors_root || "").replace(/[\\/]+$/, "");
      if (root && p.length > root.length + 1 && p.slice(0, root.length).toLowerCase() === root.toLowerCase() && /[\\/]/.test(p[root.length])) {
        return p.slice(root.length + 1);
      }
      return p;
    }

    function paintPlanned() {
      const hadFocus = refresh === document.activeElement;   // read before the button moves into the new head
      const items = planned && Array.isArray(planned.items) ? planned.items : null;
      const head = h(
        "div",
        { class: "set-planned-head" },
        h("h3", { class: "set-subtitle", text: "Planned writes" }),
        h("span", { class: "meta", text: planned && planned.generated_at ? `What live sync would write now. Checked ${stamp(planned.generated_at)}.` : "What live sync would write now." }),
        h("span", { class: "spacer" }),
        refresh,
      );
      let content;
      if (!items) {
        content = emptyState(plannedError ? `Planned writes could not load. ${plannedError.message || ""}`.trim() : "Loading planned writes.");
      } else if (!items.length) {
        content = emptyState("Nothing to write. Vendors with a folder appear here once they have notes.");
      } else {
        content = h("div", { class: "set-table-wrap" }, h(
          "table",
          { class: "table set-planned-table" },
          h("thead", {}, h("tr", {}, ["Vendor", "File", "Action", "Size", "Reason"].map((t, i) => h("th", { scope: "col", class: i === 3 ? "num" : null, text: t })))),
          h("tbody", {}, items.map((it) => {
            const [label, cls] = ACTIONS[it.action] || [it.action, null];
            return h(
              "tr",
              { dataset: { categoryId: it.category_id } },
              h("td", {}, h("a", { href: `#/category/${it.category_id}`, text: it.name })),
              h("td", { class: "mono set-path-cell", text: shownPath(it.path), title: it.path || null }),
              h("td", {}, badge(label, cls)),
              h("td", { class: "num", text: it.bytes ? formatBytes(it.bytes) : "" }),
              h("td", { class: "set-reason", text: it.reason || "" }),
            );
          })),
        ));
      }
      plannedSlot.replaceChildren(head, content);
      if (hadFocus) refresh.focus({ preventScroll: true });   // the same button moved back in: keep the keyboard on it
    }

    async function loadPlanned() {
      try {
        planned = await get("/api/sync/planned");
        plannedError = null;
      } catch (err) {
        plannedError = err;
      }
      if (!alive) return;
      paintPlanned();
      if (mode() !== "live") repaint();   // the explanation quotes the planned counts
    }

    async function choose(value) {
      if (value === mode()) return;
      try {
        await post("/api/sync/mode", { mode: value });
      } catch {
        return;
      }
      if (!alive) return;
      S.sync_mode = value;
      state.settings = { ...state.settings, sync_mode: value };
      emit("settings-changed", { key: "sync_mode", value, settings: state.settings });
      await refreshSync().catch(() => {});
      if (!alive) return;
      repaint();
      loadPlanned();
      toast(value === "live" ? "Live sync is on." : value === "dry_run" ? "Dry run is on. Nothing is written." : "Vendor sync is off.", { kind: "success" });
    }

    // Without a Vendors folder the section is one line; with one, what it does, the shared folder line, the
    // mode, live sync, and planned writes
    const desc = h("p", { class: "set-desc" });
    const shared = h("p", { class: "set-desc set-sync-shared", text: SHARED_FOLDER });
    const modeRow = settingRow("Mode", null, h("div", { class: "set-mode" }, seg.el, modeHelp));
    function paintSetUp() {
      const ready = sourceSetUp("vendors");
      desc.textContent = ready ? SYNC_DESC : NO_VENDORS_FOLDER;
      for (const part of [shared, modeRow, liveSlot, plannedSlot]) part.hidden = !ready;
    }

    repaint();
    paintPlanned();
    paintSetUp();
    subs.push(on("sources-changed", () => {
      if (alive) paintSetUp();
    }));
    const el = section("set-sync", "Vendor sync", null, desc, shared, modeRow, liveSlot, plannedSlot);
    return { el, repaint, loadPlanned };
  })();

  // -- Renewal dates feed -----------------------------------------------------------

  function feedSection() {
    let status = feedR.status === "fulfilled" ? feedR.value : null;
    const statusSlot = h("div", { class: "set-feed-status", "aria-live": "polite" });
    const refreshBtn = button("Refresh now", async () => {
      setBusy(refreshBtn, true);
      let r;
      try {
        r = await post("/api/feed/refresh", {});
      } catch {
        setBusy(refreshBtn, false);
        return;
      }
      setBusy(refreshBtn, false);
      if (!alive) return;
      if (r && r.as_of) {
        state.feed = { ...(state.feed || {}), as_of: r.as_of, warnings: r.warnings || [] };
        status = { ...(status || {}), as_of: r.as_of, last_attempt: r.as_of, warnings: r.warnings || [] };
        paint();
      }
      await loadStatus();
      const finished = r && (r.as_of || typeof r.ok === "boolean");
      if (!finished) setTimeout(() => alive && loadStatus(), 2000);   // ran as a background job
      toast(r && r.ok === false ? "Renewal dates not updated. See the lines above." : finished ? "Renewal dates refreshed." : "Refresh started.",
        { kind: r && r.ok === false ? "warn" : "success" });
    }, { icon: "refresh-cw" });

    async function loadStatus() {
      try {
        status = await get("/api/feed/status");
      } catch {
        return;
      }
      if (alive) paint();
    }

    function paint() {
      const s = status || {};
      const lines = [];
      lines.push(h("p", { class: "set-feed-asof" }, icon("clock", { size: 14 }), h("span", { text: s.as_of ? `As of ${fmt.dateTime(s.as_of)}` : "Never read" })));
      if (s.last_attempt && s.last_attempt !== s.as_of) {
        // The last read failed: a file that was not found is the usual reason; any other reason is
        // in its own line below
        const missing = (s.warnings || []).some((w) => / not found: /.test(String(w)));
        const text = `Last try ${fmt.dateTime(s.last_attempt)}.${missing ? " The files below were not found." : ""}`;
        lines.push(h("p", { class: "meta set-feed-try", text }));
      }
      if (s.tracker_file) lines.push(h("p", { class: "meta" }, "Renewals tracker: ", h("span", { class: "mono", text: fileName(s.tracker_file), title: s.tracker_file })));
      for (const w of s.warnings || []) lines.push(h("p", { class: "set-warning" }, icon("triangle-alert", { size: 14 }), h("span", { text: w })));
      // SPEC 9: offer the newest tracker file in the folder (the server lists candidates newest first), one only.
      const cand = (s.candidates || [])[0];
      if (cand) {
        lines.push(h(
          "div",
          { class: "set-candidate" },
          h("span", { text: "Newest renewals tracker in its folder: " }),
          h("span", { class: "mono", text: fileName(cand), title: cand }),
          button("Use this file", async () => {
            const r = await saveSettings({ tracker_path: cand });
            if (r) {
              S.tracker_path = (r.settings && r.settings.tracker_path) || cand;
              for (const g of groups) g();   // the Paths field shows it, and a later Save there does not send the old path
              toast("Renewals tracker updated. Refreshing.", { kind: "success" });
              setTimeout(loadStatus, 1500);
            }
          }, { ghost: true }),
        ));
      }
      statusSlot.replaceChildren(...lines);
    }

    paint();
    const later = () => setTimeout(() => {
      if (alive) loadStatus();
    }, 1500);
    return section(
      "set-feed",
      "Renewal dates",
      "Read only. The renewals tracker and the contract matrix are copied to a temp folder and read from the copy.",
      settingRow("Status", null, h("div", { class: "set-inline set-feed-row" }, statusSlot, refreshBtn)),
      toggleRow("feed_tracker_enabled", "Renewals tracker", "End dates and non-renewal notice dates.", later),
      toggleRow("feed_matrix_enabled", "Contract matrix deadlines", "Quote expiry, PO cut, payment due, and other open deadlines.", later),
      fieldGroup([{
        key: "feed_refresh_minutes",
        label: "Refresh every",
        help: "Minutes between automatic refreshes (5 to 1440).",
        type: "number",
        min: 5,
        max: 1440,
        short: true,
        validate: (v) => (/^\d+$/.test(v) && Number(v) >= 5 && Number(v) <= 1440 ? null : "Use a whole number of minutes from 5 to 1440."),
        parse: (v) => Number(v),
      }]),
      listSetting("feed_done_statuses", "Statuses treated as done", "Renewals tracker rows with these Renewal Status values are hidden.", "Renewal Status"),
    );
  }

  // -- Appearance and notes ----------------------------------------------------------

  function lookSection() {
    // Saved when a look is picked. The window draws a pick at once and goes back to the saved look when its save is
    // refused (main.js follows the setting, which state.saveSettings sets first and puts back). Saves go one at a
    // time: a pick made while a save is out waits for its answer, and only the latest pick is sent then, so the
    // list, the window and the stored look end on the same one. Only a refused save of the latest pick puts the
    // saved look back in the list.
    const lookId = "set-look-select";   // not set-look: that is this section
    const look = h(
      "select",
      { class: "select", id: lookId, value: lookName(S.look) },
      LOOKS.map(([value, name]) => h("option", { value, text: name })),
    );
    let lookSaves = Promise.resolve();
    look.addEventListener("change", () => {
      const pick = look.value;
      lookSaves = lookSaves.then(async () => {
        if (pick !== look.value || pick === lookName(S.look)) return;   // a later pick took its place, or it is saved
        const r = await saveSettings({ look: pick });
        if (r) S.look = r.settings && "look" in r.settings ? r.settings.look : pick;
        else if (alive && look.value === pick) look.value = lookName(S.look);
      });
    });
    const theme = segmented("Theme", [["system", "System"], ["light", "Light"], ["dark", "Dark"]], S.theme || "system", async (v) => {
      if (v === (S.theme || "system")) return;
      theme.paint(v);
      const r = await saveSettings({ theme: v });
      if (r) S.theme = v;
      theme.paint(S.theme || "system");
    });
    // Saved when a month is picked, as Theme is. Each arrow key press saves, so an answer can come back after the next
    // press: an answer never moves the select, which keeps the latest pick, and only a refused save of the latest
    // pick puts the saved month back
    const fiscalId = "set-fiscal_year_start_month";
    const fiscal = h(
      "select",
      { class: "select", id: fiscalId, value: String(fiscalMonth(S.fiscal_year_start_month)) },
      MONTH_NAMES.map((name, i) => h("option", { value: String(i + 1), text: name })),
    );
    let sentMonth = fiscalMonth(S.fiscal_year_start_month);   // the month of the latest save, else the saved month
    let monthSaves = 0;                                        // saves started: an answer knows if it is the latest
    fiscal.addEventListener("change", async () => {
      const month = Number(fiscal.value);
      if (month === sentMonth) return;
      sentMonth = month;
      const mine = (monthSaves += 1);
      const r = await saveSettings({ fiscal_year_start_month: month });
      if (r) S.fiscal_year_start_month = r.settings && "fiscal_year_start_month" in r.settings ? r.settings.fiscal_year_start_month : month;
      else if (mine === monthSaves) {
        sentMonth = fiscalMonth(S.fiscal_year_start_month);
        if (alive) fiscal.value = String(sentMonth);
      }
    });
    return section(
      "set-look",
      "Appearance and notes",
      null,
      settingRow(LOOK_LABEL, LOOK_HELP, look, lookId),
      settingRow("Theme", "System follows the Windows setting.", theme.el),
      settingRow(FISCAL_LABEL, FISCAL_HELP, fiscal, fiscalId),
      fieldGroup([{
        key: "organization_name",
        label: "Organization",
        help: ORGANIZATION_HELP,
        spell: true,
        autocomplete: "organization",
        validate: organizationProblem,
      }]),
      fieldGroup([{
        key: "servicenow_base_url",
        label: "ServiceNow base URL",
        help: "ServiceNow numbers like RITM0012345 open a search there. Leave empty to only copy them.",
        type: "url",
        placeholder: "https://your-instance.service-now.com",
        validate: (v) => (!v || /^https?:\/\/[^\s/]+\S*$/i.test(v) ? null : "Use a full address that starts with https://"),
        parse: (v) => v.replace(/\/+$/, ""),
      }]),
      fieldGroup([{
        key: "day_template",
        label: "Day template",
        help: "Lines each new day starts with. One line per bullet. Start a line with two spaces to indent it.",
        type: "textarea",
        spell: true,
        placeholder: "Empty by default",
      }]),
    );
  }

  // -- App ---------------------------------------------------------------------------

  /** A sentence that ends with a period (server details usually have none). */
  function sentence(text) {
    const t = String(text || "").trim();
    return /[.?]$/.test(t) ? t : `${t}.`;
  }

  function warningLine(text) {
    return h("p", { class: "set-warning" }, icon("triangle-alert", { size: 14 }), h("span", { text }));
  }

  /** The daily backup on this PC, and its copy in the folder Claude reads when one is set. */
  function backupLines(b) {
    const folder = h("span", { class: "mono", text: b.folder || "" });
    const lines = [b.last_date
      ? h("p", {}, `Last backup ${fmt.date(b.last_date)} in `, folder, ". The newest 30 are kept.")
      : h("p", {}, "No backup yet. Daily backups go to ", folder, ". The newest 30 are kept.")];
    if (b.error) lines.push(warningLine(sentence(`The last try failed: ${b.error}`)));
    if (String(S.mirror_root || "").trim()) {
      lines.push(b.mirror_error
        ? warningLine(sentence(`Copy in the folder Claude reads failed: ${b.mirror_error}`))
        : h("p", { class: "meta", text: `Copy in the folder Claude reads: ${b.mirror_last_date ? fmt.date(b.mirror_last_date) : "none yet"}.` }));
    }
    return lines;
  }

  function appSection() {
    const restartNote = h("p", { class: "set-warning", hidden: true });
    function paintRestart() {
      const needed = restartRequired.includes("port");
      restartNote.hidden = !needed;
      restartNote.replaceChildren(icon("info", { size: 14 }), h("span", { text: `To use port ${S.port}, quit, then start SAM Daybook again.` }));
    }
    paintRestart();
    const port = fieldGroup([{
      key: "port",
      label: "Port",
      help: "Change this only if SAM Daybook says the port is in use. Takes effect after you quit and start it again.",
      type: "number",
      min: 1024,
      max: 65535,
      short: true,
      validate: (v) => (/^\d+$/.test(v) && Number(v) >= 1024 && Number(v) <= 65535 ? null : "Use a port from 1024 to 65535."),
      parse: (v) => Number(v),
    }], () => {
      paintRestart();
      toast("Saved. Quit, then start SAM Daybook again to use the new port.", { kind: "success" });
    });
    const quit = button("Quit SAM Daybook", () => quitApp(), { icon: "power" });
    return section(
      "set-app",
      "App",
      null,
      port,
      restartNote,
      info.app_on_removable_drive
        ? settingRow("Start at login", LOGIN_HELP, h("p", { class: "set-login-off", text: LOGIN_ON_THE_DRIVE }))
        : toggleRow("start_at_login", "Start at login", LOGIN_HELP),
      backup ? settingRow("Backups", null, h("div", { class: "set-backup" }, ...backupLines(backup))) : null,
      settingRow("Folders", "Open a folder in File Explorer.", h(
        "div",
        { class: "set-folder-buttons" },
        button("Open folder Claude reads", () => openFolder("mirror"), { icon: "folder" }),
        button("Open backups folder", () => openFolder("backups"), { icon: "folder" }),
        button("Open logs folder", () => openFolder("logs"), { icon: "folder" }),
        button("Open data folder", () => openFolder("data"), { icon: "folder" }),
      )),
      settingRow("Quit", "Saves your notes, then stops the app. Closing the window leaves it running.", quit),
    );
  }

  // -- Recently deleted --------------------------------------------------------------

  function deletedSection() {
    let items = deletedR.status === "fulfilled" ? (deletedR.value && deletedR.value.items) || [] : null;
    const listEl = h("div", { class: "set-deleted" });
    function paint() {
      if (!items) {
        listEl.replaceChildren(emptyState("Recently deleted could not load."));
        return;
      }
      if (!items.length) {
        listEl.replaceChildren(emptyState("Nothing deleted in the last 30 days."));
        return;
      }
      listEl.replaceChildren(h("ul", { class: "list" }, items.map((it) => h(
        "li",
        { class: "set-deleted-row", dataset: { blockId: it.id } },
        h(
          "div",
          { class: "set-deleted-text" },
          h("span", { class: "set-deleted-line" }, it.kind === "task" ? badge("Task") : null,
            h("span", { class: it.text ? null : "muted", text: it.text || "Empty line" })),
          h("span", { class: "meta", text: `From ${fmt.date(it.day)}. Deleted ${stamp(it.deleted_at)}.` }),
        ),
        button("Restore", (e) => restore(it, e.currentTarget), { icon: "rotate-ccw" }),
      ))));
    }
    async function restore(it, btn) {
      setBusy(btn, true);
      let block;
      try {
        block = await post(`/api/deleted/${encodeURIComponent(it.id)}/restore`, {});
      } catch {
        setBusy(btn, false);
        return;
      }
      if (!alive) return;
      const index = items.indexOf(it);
      const hadFocus = btn === document.activeElement;
      items = items.filter((x) => x.id !== it.id);
      paint();
      if (hadFocus) {
        // Keep the keyboard in the list: the next Restore button, else the section heading.
        const next = listEl.querySelectorAll(".set-deleted-row button")[Math.min(index, items.length - 1)];
        (next || document.getElementById("set-deleted-title")).focus();
      }
      const day = (block && block.day) || it.day;
      emit("day-remote-changed", { date: day });
      if ((block && block.task) || it.kind === "task") emit("tasks-changed");
      toast(`Restored to ${fmt.date(day)}.`, {
        kind: "success",
        actions: [{ label: "Show", onClick: () => jumpTo(day, (block && block.id) || it.id) }],
      });
    }
    paint();
    return section("set-deleted", "Recently deleted", "Deleted lines stay here for 30 days. Restore puts a line back on its day.", listEl);
  }

  // -- page ----------------------------------------------------------------------------

  const jump = h("nav", { class: "set-jump", "aria-label": "Settings sections" }, SECTIONS.map(([id, label]) => h("button", {
    type: "button",
    class: "btn small ghost",
    text: label,
    onClick: () => {
      const target = document.getElementById(id);
      if (!target) return;
      target.scrollIntoView({ block: "start" });
      const heading = target.querySelector(".set-title");
      if (heading) heading.focus({ preventScroll: true });
    },
  })));

  page.append(
    pageHeader("Settings", h("span", { class: "set-version" },
      h("span", { text: `${state.app === "sam-daybook" || !state.app ? "SAM Daybook" : state.app}${state.version ? ` ${state.version}` : ""}` }),
      // A badge names a test profile; the real profile has none
      profile.name && profile.name !== "real" ? badge(`Profile: ${profile.name}`, "accent") : null)),
    jump,
    pathsSection(),
    foldersSection(),
    categoriesSection(),
    sync.el,
    feedSection(),
    lookSection(),
    appSection(),
    deletedSection(),
  );

  subs.push(on("sync-changed", () => {
    if (alive) sync.repaint();
  }));
  sync.loadPlanned();   // after the page is on screen (H1)

  // The jump bar sticks below the banners, one row of buttons or more in a narrow column: its height goes to
  // --set-jump-h on the column, whose scroll padding (app.css) then keeps focus from stopping under the bar
  // (WCAG 2.4.11).
  const column = el.closest(".main") || document.getElementById("main");
  const jumpSize = column && typeof ResizeObserver === "function" ? new ResizeObserver(() => {
    if (alive) column.style.setProperty("--set-jump-h", `${Math.ceil(jump.getBoundingClientRect().height)}px`);
  }) : null;
  if (jumpSize) jumpSize.observe(jump);

  return {
    unmount() {
      alive = false;
      subs.forEach((off) => off());
      if (jumpSize) {
        jumpSize.disconnect();
        column.style.removeProperty("--set-jump-h");
      }
    },
  };
}
